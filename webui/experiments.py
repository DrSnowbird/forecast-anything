"""Saved forecast comparisons, fine-tuning jobs and walk-forward backtests."""

import hashlib
import json
import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator

from .benchmarks import benchmark_status, benchmark_suite_status, run_benchmark
from .market_data import (
    DEMO_END, DEMO_START, NY, ResearchError, bar_records, bar_windows, completed_session_bar_counts,
    context_start, frame_from_records, schedule,
)
from .model_catalog import AVAILABLE_MODELS, ModelKey
from .research import (
    DEFAULT_SIGNAL_THRESHOLD_BPS, SOURCE_LABELS, DataSelection, ForecastQuery, add_forecast_signal,
    price_move_signal, trade_signal,
)
from .series import SeriesDatasets
from .series_experiments import SeriesBacktestQuery, SeriesExperiments
from .series_models import dataset_short_name
from .series_model_catalog import TIMESFM_KEY

LOG = logging.getLogger(__name__)


class ModelSelection(BaseModel):
    model_keys: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_models(self):
        if len(set(self.model_keys)) != len(self.model_keys):
            raise ValueError("Select each model once.")
        return self


class ComparisonQuery(ForecastQuery, ModelSelection):
    model_keys: list[str] = Field(min_length=2, max_length=6)


class StrategySettings(BaseModel):
    threshold_bps: float | None = Field(default=None, ge=0, le=10000)
    fee_bps: float = Field(default=1, ge=0, le=1000)
    slippage_bps: float = Field(default=2, ge=0, le=1000)
    capital: float = Field(default=10000, gt=0, le=1_000_000_000)


class BacktestQuery(DataSelection, ModelSelection):
    start: date
    end: date
    lookback: int = Field(default=64, ge=32, le=2048)
    horizon: int = Field(default=5, ge=1, le=120)
    stride: int = Field(default=5, ge=1, le=8000)
    buy_threshold_bps: float | None = Field(default=None, ge=0, le=10000)
    sell_threshold_bps: float | None = Field(default=None, ge=0, le=10000)
    strategy: StrategySettings | None = None

    def signal_thresholds(self):
        legacy_threshold = self.strategy.threshold_bps if self.strategy else None
        default = DEFAULT_SIGNAL_THRESHOLD_BPS if legacy_threshold is None else legacy_threshold
        buy = default if self.buy_threshold_bps is None else self.buy_threshold_bps
        sell = default if self.sell_threshold_bps is None else self.sell_threshold_bps
        return buy, sell

    @model_validator(mode="after")
    def valid_dates(self):
        if not 1900 <= self.start.year <= self.end.year <= 2100 or self.start > self.end:
            raise ValueError("Choose a valid test date range.")
        return self


class FineTuneQuery(DataSelection):
    name: str = Field(default="", max_length=70)
    source_path: str | None = Field(default=None, max_length=1024)
    model_key: ModelKey = "kronos-small"
    start: date
    train_end: date
    validation_end: date
    test_start: date | None = None
    test_end: date | None = None
    lookback: int = Field(default=64, ge=32, le=2048)
    horizon: int = Field(default=5, ge=1, le=120)
    epochs: int = Field(default=2, ge=1, le=30)
    batch_size: int = Field(default=4, ge=1, le=64)
    learning_rate: float = Field(default=0.00001, gt=0, le=0.01)
    seed: int = Field(default=42, ge=0, le=2**32 - 1)
    stride: int = Field(default=5, ge=1, le=8000)

    @field_validator("name", "source_path", mode="before")
    @classmethod
    def strip_name(cls, name):
        return name.strip() if isinstance(name, str) else name

    @model_validator(mode="after")
    def valid_splits(self):
        if not (1900 <= self.start.year and self.start <= self.train_end < self.validation_end
                and self.validation_end.year <= 2100):
            raise ValueError("Validation must follow training.")
        if self.lookback + self.horizon > AVAILABLE_MODELS[self.model_key]["context_length"]:
            raise ValueError("Lookback and horizon together exceed the base model context.")
        if self.test_start is not None or self.test_end is not None:
            if self.test_start is None or self.test_end is None or not (
                self.validation_end < self.test_start <= self.test_end and self.test_end.year <= 2100
            ):
                raise ValueError("The test period must follow validation.")
        return self


class TestRangeQuery(DataSelection):
    validation_end: date = Field(ge=date(1900, 1, 1), lt=date(2100, 12, 31))
    horizon: int = Field(ge=1, le=120)


class JobCancelled(Exception):
    pass


def backtest_metrics(predictions):
    rows = pd.DataFrame(predictions)
    scored = rows[rows.actual.notna()]
    metrics = []
    for lead, sample in scored.groupby("lead"):
        error = sample.forecast - sample.actual
        baseline = sample.baseline - sample.actual
        nonzero = sample.actual != 0
        metrics.append({
            "lead": int(lead),
            "bars": len(sample),
            "mae": float(error.abs().mean()),
            "rmse": float(np.sqrt(error.pow(2).mean())),
            "mape": float((error[nonzero] / sample.actual[nonzero]).abs().mean()) if nonzero.any() else None,
            "bias": float(error.mean()),
            "baseline_mae": float(baseline.abs().mean()),
            "baseline_rmse": float(np.sqrt(baseline.pow(2).mean())),
            "direction_accuracy": float((np.sign(sample.forecast - sample.baseline)
                                         == np.sign(sample.actual - sample.baseline)).mean()),
        })
        if {"p10", "p90"}.issubset(sample):
            bounded = sample.dropna(subset=["p10", "p90"])
            if not bounded.empty:
                metrics[-1]["interval_coverage"] = float(
                    ((bounded.actual >= bounded.p10) & (bounded.actual <= bounded.p90)).mean()
                )
    return metrics


def backtest_signal_summary(signals, predictions):
    observed = {(point["cutoff"], point["timestamp"]): point["actual"] for point in predictions}
    summary = {side: {"signal": side, "count": 0, "scored": 0, "matched": 0} for side in ("Buy", "Sell", "Hold")}
    for signal in signals:
        row = summary[signal["side"]]
        row["count"] += 1
        actual = observed.get((signal["cutoff"], signal["target"]))
        if actual is None:
            continue
        actual_side = price_move_signal(
            signal["baseline"], actual, signal["buy_threshold_bps"], signal["sell_threshold_bps"],
        )
        row["scored"] += 1
        row["matched"] += int(actual_side == signal["side"])
    for row in summary.values():
        row["match_rate"] = row["matched"] / row["scored"] if row["scored"] else None
    return list(summary.values())


class Experiments:
    def __init__(self, research):
        self.research = research
        self.market = research.market
        self.root = research.root / "experiments"
        self.series = SeriesDatasets(self.market)
        self.series_experiments = SeriesExperiments(self)
        self.benchmark_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="series-benchmark")
        with closing(self.market.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS experiments (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, request TEXT NOT NULL, state TEXT NOT NULL,
                progress TEXT, result TEXT, error TEXT
            )""")
            db.execute("""UPDATE experiments SET state='failed', error='The worker restarted before this job finished.'
                          WHERE state IN ('queued', 'running')""")

    def get(self, key):
        with closing(self.market.connect()) as db:
            row = db.execute(
                "SELECT kind, request, state, progress, result, error FROM experiments WHERE id=?", (key,),
            ).fetchone()
        if row is None:
            raise ResearchError("Job was not found.", 404)
        kind, request, state, progress, result, error = row
        request = json.loads(request)
        result = json.loads(result) if result else None
        if kind == "backtest" and result:
            for model in result["models"]:
                if any("rmse" not in entry for entry in model["metrics"]):
                    model["metrics"] = backtest_metrics(model["predictions"])
                if "signals" not in model:
                    query = BacktestQuery.model_validate(request)
                    model["signals"] = [
                        trade_signal(point["cutoff"], point["timestamp"], point["baseline"], point["forecast"],
                                     query.horizon, *query.signal_thresholds())
                        for point in model["predictions"] if point["lead"] == query.horizon
                    ]
                if "signal_summary" not in model:
                    model["signal_summary"] = backtest_signal_summary(model["signals"], model["predictions"])
        if kind == "comparison" and result:
            for model in result["models"]:
                add_forecast_signal(model.get("result"), request)
        return {"id": key, "kind": kind, "request": request, "state": state,
                "progress": json.loads(progress) if progress else None,
                "result": result, "error": error}

    def recent(self, kind=None):
        with closing(self.market.connect()) as db:
            rows = db.execute("""SELECT id, kind, request, state FROM experiments
                                WHERE (? IS NULL OR kind=?) ORDER BY rowid DESC LIMIT 15""", (kind, kind))
            return [{"id": key, "kind": job_kind, "request": json.loads(request), "state": state}
                    for key, job_kind, request, state in rows]

    def submit(self, kind, query):
        if kind == "comparison":
            keys = query.model_keys
            cutoff = query.cutoff
        elif kind == "backtest":
            keys = query.model_keys
            cutoff = query.start
        elif kind in {"series", "series-backtest", "series-finetune"}:
            if kind == "series-finetune":
                self.research.resolve_model(TIMESFM_KEY)
            keys, cutoff = [], None
        elif kind == "series-benchmark":
            for model in query.models:
                reason = benchmark_status(model)
                if reason:
                    raise ResearchError(reason, 503)
            reason = benchmark_suite_status(query.suite)
            if reason:
                raise ResearchError(reason, 503)
            keys, cutoff = [], None
        else:
            keys = []
            cutoff = None
            if query.test_end and query.test_end > self.market.now().tz_convert(NY).date():
                raise ResearchError("The held-out test end date is in the future.")
        key = uuid4().hex
        with closing(self.market.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if kind in {"series", "series-backtest"}:
                models = query.selected_models if kind == "series" else query.model_keys
                for model_key in models:
                    self.series_experiments.require_model(db, model_key)
            for model_key in keys:
                self.research.require_published_model(db, model_key)
                model = self.research.validate_model(model_key, query.interval, query.lookback, cutoff)
                if kind == "backtest" and model.get("validation_end") == query.start.isoformat():
                    raise ResearchError("The test period must start after the model's validation period.")
            db.execute("INSERT INTO experiments (id, kind, request, state) VALUES (?, ?, ?, 'queued')",
                       (key, kind, query.model_dump_json()))
        worker = self.benchmark_worker if kind == "series-benchmark" else self.research.worker
        worker.submit(self.process, key, kind, query)
        return self.get(key)

    def benchmark(self, key, query):
        return run_benchmark(self, key, query)

    def cancel(self, key):
        with closing(self.market.connect()) as db, db:
            db.execute("UPDATE experiments SET state='cancelled' WHERE id=? AND state IN ('queued', 'running')", (key,))
        return self.get(key)

    def check_active(self, key):
        with closing(self.market.connect()) as db:
            if not db.execute("SELECT 1 FROM experiments WHERE id=? AND state='running'", (key,)).fetchone():
                raise JobCancelled

    def progress(self, key, message, done=None, total=None, result=None, *, unit=None):
        progress = {"message": message, "done": done, "total": total}
        if unit:
            progress["unit"] = unit
        status = json.dumps(progress)
        with closing(self.market.connect()) as db, db:
            updated = db.execute("""UPDATE experiments SET progress=?, result=coalesce(?, result)
                                    WHERE id=? AND state='running'""",
                                 (status, json.dumps(result, allow_nan=False) if result is not None else None, key))
            if not updated.rowcount:
                raise JobCancelled

    def process(self, key, kind, query):
        with closing(self.market.connect()) as db, db:
            claimed = db.execute("UPDATE experiments SET state='running' WHERE id=? AND state='queued'", (key,)).rowcount
        if not claimed:
            return
        try:
            handler = {"comparison": self.compare, "backtest": self.backtest, "finetune": self.finetune,
                       "series": self.series_experiments.forecast, "series-backtest": self.series_experiments.backtest,
                       "series-finetune": self.series_experiments.finetune, "series-benchmark": self.benchmark}[kind]
            result = handler(key, query)
            checkpoint = None
            if kind == "series-finetune":
                result, checkpoint = result
            state = "completed"
            error = None
            if kind == "comparison" and all(item["state"] == "failed" for item in result["models"]):
                state, error = "failed", "All model forecasts failed."
        except JobCancelled:
            return
        except Exception as exc:
            LOG.exception("Research job %s failed", key)
            state, result = "failed", None
            error = str(exc) if isinstance(exc, ResearchError) else "The job failed. Check the server log for details."
        linked = None
        linked_kind = "backtest"
        if kind == "finetune" and state == "completed" and query.test_start is not None:
            linked = BacktestQuery(**query.model_dump(include={"symbol", "source", "interval", "adjustment", "dataset_id",
                                                               "lookback", "horizon", "stride"}),
                                   model_keys=[result["model_key"], query.model_key],
                                   start=query.test_start, end=query.test_end)
        if kind == "series-finetune" and state == "completed" and query.test_start is not None:
            linked_kind = "series-backtest"
            linked = SeriesBacktestQuery(**query.model_dump(include={"dataset_id", "timestamp_column", "value_column",
                                                                     "cadence", "missing", "lookback", "horizon", "stride"}),
                                         model_keys=[result["model_key"], TIMESFM_KEY],
                                         start=query.test_start, end=query.test_end)
        if linked:
            result["backtest_id"] = uuid4().hex
        with closing(self.market.connect()) as db, db:
            updated = db.execute("""UPDATE experiments SET state=?, error=?, result=coalesce(?, result)
                                    WHERE id=? AND state='running'""",
                                 (state, error, json.dumps(result, allow_nan=False) if result is not None else None, key))
            if updated.rowcount and kind == "finetune" and state == "completed":
                db.execute("INSERT INTO tuned_models (id, metadata) VALUES (?, ?)",
                           (result["model_key"], json.dumps(result["model"])))
            if updated.rowcount and kind == "series-finetune" and state == "completed":
                self.series_experiments.registry.register(db, checkpoint)
            if updated.rowcount and linked:
                db.execute("INSERT INTO experiments (id, kind, request, state) VALUES (?, ?, ?, 'queued')",
                           (result["backtest_id"], linked_kind, linked.model_dump_json()))
        if kind == "finetune" and state == "completed" and not updated.rowcount:
            shutil.rmtree(self.research.root / "checkpoints" / result["model_key"], ignore_errors=True)
        elif updated.rowcount and linked:
            self.process(result["backtest_id"], linked_kind, linked)

    def retry_comparison(self, key):
        value = self.get(key)
        result = value["result"]
        if value["kind"] != "comparison" or value["state"] not in ("failed", "completed") or not (
            result and any(item["state"] == "failed" for item in result["models"])
        ):
            raise ResearchError("There are no failed model forecasts to retry.", 409)
        query = ComparisonQuery.model_validate(value["request"])
        with closing(self.market.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for entry in result["models"]:
                if entry["state"] == "failed":
                    self.research.require_published_model(db, entry["key"])
                    self.research.resolve_model(entry["key"])
            claimed = db.execute("""UPDATE experiments SET state='queued', error=NULL
                                    WHERE id=? AND state IN ('failed','completed')""", (key,)).rowcount
        if claimed:
            self.research.worker.submit(self.process, key, "comparison", query)
        return self.get(key)

    def snapshot(self, key, records):
        folder = self.root / key
        folder.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(records, separators=(",", ":"), allow_nan=False).encode()
        (folder / "data.json").write_bytes(encoded)
        return hashlib.sha256(encoded).hexdigest()

    def compare(self, key, query):
        prior = self.get(key)["result"]
        if prior is None:
            self.progress(key, "Preparing shared forecast inputs")
            history, dates, actuals, requested_cutoff = self.research.forecast_inputs(query)
            inputs = {"bars": bar_records(history), "dates": [stamp.isoformat() for stamp in dates],
                      "actuals": actuals, "cutoff": requested_cutoff}
            self.snapshot(key, inputs)
            entries = [{"key": model_key, "name": self.research.resolve_model(model_key)["name"], "state": "queued"}
                       for model_key in query.model_keys]
        else:
            inputs = json.loads((self.root / key / "data.json").read_bytes())
            history = frame_from_records(inputs["bars"])
            dates = pd.DatetimeIndex(pd.to_datetime(inputs["dates"], utc=True))
            actuals, requested_cutoff = inputs["actuals"], inputs["cutoff"]
            entries = prior["models"]
        result = {"models": entries}
        for i, entry in enumerate(entries):
            if entry["state"] == "completed":
                continue
            entry.update(state="running", error=None)
            self.progress(key, "Forecasting with " + entry["name"], i, len(entries), result)
            try:
                model_query = query.model_copy(update={"model_key": entry["key"]})
                forecast = self.research.forecast_result(model_query, history, dates, actuals, requested_cutoff)
                entry.update(state="completed", result=forecast)
            except Exception as error:
                LOG.exception("Comparison %s model %s failed", key, entry["key"])
                entry.update(state="failed", error=str(error) if isinstance(error, ResearchError) else "Model inference failed.")
            self.progress(key, "Forecasting", i + 1, len(entries), result)
        return result

    def bars(self, query, start, end):
        today = self.market.now().tz_convert(NY).date()
        if end > today:
            raise ResearchError("The selected end date is in the future.")
        if (end - start).days > 3660:
            raise ResearchError("Choose a range of ten years or less.")
        if query.source == "alpaca":
            count = self.research.alpaca_bar_counts(start, end, query.interval).sum()
        elif query.source == "demo":
            demo_start, demo_end = max(start, DEMO_START), min(end, DEMO_END)
            if demo_start > demo_end:
                raise ResearchError("The range does not overlap the Demo data.")
            count = completed_session_bar_counts(
                schedule(demo_start, demo_end), query.interval, pd.Timestamp(demo_end, tz=NY) + pd.Timedelta(1, unit="day"),
            ).sum()
        else:
            count = 0
        if count > 24_000:
            raise ResearchError("Choose a shorter range or a coarser interval for this local job (24,000-bar limit).")
        frame = self.market.bars(query.source, query.symbol, query.interval, start, end,
                                 query.adjustment, query.dataset_id)
        if frame.empty:
            raise ResearchError("No completed bars were found for this range.")
        if len(frame) > 24_000:
            raise ResearchError("Choose a shorter range for this local job (24,000-bar limit).")
        return frame

    def backtest(self, key, query):
        self.progress(key, "Preparing historical snapshot")
        frame = self.bars(query, context_start(query.start, query.interval, query.lookback), query.end)
        fingerprint = self.snapshot(key, bar_records(frame))
        dates = frame.index.tz_convert(NY).date
        first = frame.index.searchsorted(pd.Timestamp(query.start, tz=NY))
        openings = {right: left for _, left, right, _ in bar_windows(
            schedule(query.start, query.end), query.interval,
        )}
        stamps = pd.DatetimeIndex(list(openings))
        windows = []
        for index in range(max(query.lookback - 1, first), len(frame), query.stride):
            cutoff = frame.index[index]
            offset = stamps.searchsorted(cutoff, side="right")
            targets = stamps[offset:offset + query.horizon]
            if len(targets) < query.horizon or targets[-1] > frame.index[-1]:
                break
            windows.append((index, targets))
        if not windows:
            raise ResearchError("No complete forecast windows. Extend the test range or reduce lookback or horizon.")
        if len(windows) > 300:
            raise ResearchError(f"This backtest has {len(windows)} forecast windows. Increase the step to run at most 300.")
        market = frame.loc[dates >= query.start]
        closes = {stamp: float(close) for stamp, close in market.close.items()}
        results = []
        thresholds = query.signal_thresholds()
        total = len(windows) * len(query.model_keys)
        for model_index, model_key in enumerate(query.model_keys):
            model = self.research.validate_model(model_key, query.interval, query.lookback, query.start)
            if model.get("validation_end") and query.start <= date.fromisoformat(model["validation_end"]):
                raise ResearchError("The test period must start after the model's validation period.")
            predictions = []
            signals = []
            for number, (index, targets) in enumerate(windows):
                self.progress(key, "Backtesting " + model["name"], model_index * len(windows) + number, total)
                history = frame.iloc[index - query.lookback + 1:index + 1]
                base = float(history.close.iloc[-1])
                dist = self.research.predict_distribution(history, targets, model_key)
                if len(dist) == 4:
                    projected, _volume, lower, upper = dist
                else:
                    projected, lower, upper = dist
                cutoff = history.index[-1].isoformat()
                for lead, (stamp, forecast) in enumerate(zip(targets, projected, strict=True), 1):
                    actual = closes.get(stamp)
                    predictions.append({"cutoff": cutoff, "timestamp": stamp.isoformat(), "lead": lead,
                                        "forecast": float(forecast), "actual": actual, "baseline": base})
                    if lower is not None:
                        predictions[-1].update(p10=float(lower[lead - 1]), p90=float(upper[lead - 1]))
                terminal = predictions[-1]
                signals.append(trade_signal(cutoff, terminal["timestamp"], base, terminal["forecast"],
                                            query.horizon, *thresholds))
            metrics = backtest_metrics(predictions)
            result = {"key": model_key, "name": model["name"], "revision": model["model_revision"],
                      "scored": sum(item["bars"] for item in metrics), "expected": len(predictions),
                      "metrics": metrics, "predictions": predictions, "signals": signals,
                      "signal_summary": backtest_signal_summary(signals, predictions)}
            if model.get("runtime"):
                result["runtime"] = model["runtime"]
            if query.strategy:
                result["strategy"] = simulate(market, signals, query.strategy, openings)
            results.append(result)
        return {"models": results, "snapshot_sha256": fingerprint, "windows": len(windows)}

    def training_data(self, query):
        frame = self.bars(query, query.start, query.validation_end)
        days = frame.index.tz_convert(NY).date
        return frame, frame[days <= query.train_end], frame[days > query.train_end]

    def test_range(self, query):
        first = query.validation_end + timedelta(days=1)
        today = self.market.now().tz_convert(NY).date()
        if query.source == "csv":
            frame = self.market.uploaded_bars(query.symbol, query.interval, query.dataset_id)
            dates = frame.index.tz_convert(NY).date
            usable = dates[(dates >= first) & (dates <= today)]
            if len(usable) <= query.horizon:
                raise ResearchError("The file needs more bars after validation to cover the forecast horizon.")
            return {"start": usable[0].isoformat(), "end": usable[-1].isoformat()}
        if query.source == "demo":
            end = min(DEMO_END, today)
            first = max(first, DEMO_START)
            if first > end:
                raise ResearchError("Choose an earlier validation end to leave room for a test period.")
            counts = completed_session_bar_counts(
                schedule(first, end), query.interval, pd.Timestamp(end, tz=NY) + pd.Timedelta(1, unit="day"),
            )
        else:
            counts = self.research.alpaca_bar_counts(first, today, query.interval)
        sessions = counts[counts > 0]
        if sessions.sum() <= query.horizon:
            raise ResearchError("Choose an earlier validation end or a shorter horizon to leave enough test bars.")
        return {"start": sessions.index[0].date().isoformat(), "end": sessions.index[-1].date().isoformat()}

    def training_preview(self, query):
        _, train, validation = self.training_data(query)
        size = query.lookback + query.horizon + 1
        return {"train_bars": len(train), "validation_bars": len(validation),
                "train_windows": max(0, len(train) - size + 1),
                "validation_windows": max(0, len(validation) - size + 1)}

    def finetune(self, key, query):
        from .training import train_predictor

        self.progress(key, "Preparing training and validation data")
        frame, train, validation = self.training_data(query)
        fingerprint = self.snapshot(key, bar_records(frame))
        base = self.research.resolve_model(query.model_key)
        model_key = "tuned-" + key
        destination = self.research.root / "checkpoints" / model_key
        try:
            losses, device = train_predictor(
                query, base, train, validation, destination,
                lambda *args: self.progress(key, *args),
            )
            filename = self.market.upload_name(query.dataset_id) if query.source == "csv" else None
            short_name = dataset_short_name(filename) if filename else f"{query.symbol} {query.interval}"
            model_name = f"{base['name']} · {short_name}"
            if query.name:
                model_name += f" · {query.name}"
            metadata = {**base, "name": model_name, "model_id": model_key, "model_revision": key,
                        "base_model": query.model_key, "symbol": query.symbol, "interval": query.interval,
                        "train_end": query.train_end.isoformat(), "validation_end": query.validation_end.isoformat(),
                        "validation_last_bar": validation.index[-1].isoformat(),
                        "snapshot_sha256": fingerprint, "published": False, "created_at": datetime.now(timezone.utc).isoformat(),
                        "dataset_name": filename or SOURCE_LABELS[query.source], "dataset_short_name": short_name,
                        "dataset_id": query.dataset_id, "source": query.source, "adjustment": query.adjustment,
                        "source_path": query.source_path or None, "training_device": device,
                        "lookback": query.lookback, "horizon": query.horizon,
                        "training": query.model_dump(include={"start", "train_end", "validation_end", "test_start", "test_end",
                                                              "epochs", "batch_size", "learning_rate", "seed", "stride"},
                                                     mode="json")}
            if query.source == "csv":
                uploaded = self.market.uploaded_bars(query.symbol, query.interval, query.dataset_id)
                metadata.update(dataset_start=uploaded.index[0].tz_convert(NY).date().isoformat(),
                                dataset_end=uploaded.index[-1].tz_convert(NY).date().isoformat())
            if losses:
                best = min(losses, key=lambda row: row["validation"])
                metadata.update(best_epoch=best["epoch"], validation_loss=best["validation"])
            self.progress(key, "Registering verified checkpoint")
        except Exception:
            if destination.exists():
                shutil.rmtree(destination)
            raise
        return {"model_key": model_key, "model": metadata, "losses": losses, "device": device}


def simulate(frame, signals, settings, openings):
    """Long-only, one position at a time with next-bar execution."""
    if signals:
        start = frame.index.searchsorted(pd.Timestamp(signals[0]["cutoff"]), side="right")
        frame = frame.iloc[start:].loc[:pd.Timestamp(signals[-1]["target"])]
    else:
        frame = frame.iloc[:0]
    if frame.empty:
        return {"equity": [], "benchmark": [], "trades": [], "return": 0.0, "benchmark_return": 0.0, "drawdown": 0.0}
    entries = {}
    for signal in signals:
        next_index = frame.index.searchsorted(pd.Timestamp(signal["cutoff"]), side="right")
        if next_index < len(frame):
            entries[frame.index[next_index]] = signal
    fee = settings.fee_bps / 10_000
    slip = settings.slippage_bps / 10_000
    cash, shares = settings.capital, 0.0
    exit_time = None
    trade = None
    equity, benchmark, trades = [], [], []
    buy_hold = cash / (float(frame.open.iloc[0]) * (1 + slip) * (1 + fee))
    for stamp, bar in frame.iterrows():
        price = float(bar.close)
        time = stamp.isoformat()
        signal = entries.get(stamp)
        target = pd.Timestamp(signal["target"]) if signal and signal["side"] == "Buy" else None
        if shares == 0 and target is not None and target in frame.index:
            exit_time = target
            fill = float(bar.open) * (1 + slip)
            shares = cash / (fill * (1 + fee))
            trade = {"entry": time, "entry_time": openings[stamp].isoformat(), "entry_price": fill, "entry_cash": cash,
                     "predicted_return": signal["predicted_return"], "entry_fee": shares * fill * fee}
            cash = 0.0
        sell = signal and signal["side"] == "Sell"
        if shares and (sell or stamp == exit_time):
            fill = (float(bar.open) if sell else price) * (1 - slip)
            cash = shares * fill * (1 - fee)
            trades.append({**trade, "exit": time, "exit_price": fill, "exit_fee": shares * fill * fee,
                           "exit_time": openings[stamp].isoformat() if sell else time,
                           "exit_reason": "Sell signal" if sell else "Forecast horizon",
                           "return": cash / trade["entry_cash"] - 1})
            shares = 0.0
        liquidation = price * (1 - slip) * (1 - fee)
        equity.append({"timestamp": time, "value": cash + shares * liquidation})
        benchmark.append({"timestamp": time, "value": buy_hold * liquidation})
    values = np.array([settings.capital, *[row["value"] for row in equity]])
    return {"equity": equity, "benchmark": benchmark, "trades": trades,
            "return": float(values[-1] / settings.capital - 1),
            "benchmark_return": benchmark[-1]["value"] / settings.capital - 1,
            "drawdown": float((1 - values / np.maximum.accumulate(values)).max())}
