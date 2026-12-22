"""Shared market research and forecast runs for the web and chat interfaces."""

import csv
import hashlib
import json
import logging
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

import numpy as np
import pandas as pd
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, field_validator, model_validator

from .chronos import ChronosProvider
from .market_data import (
    ALPACA_HISTORY_START, ALPACA_PAGE_LIMIT, DEMO_END, DEMO_START, INTERVALS, NY, PRICE_COLUMNS, MarketData, ResearchError,
    bar_records, bar_windows, completed_session_bar_counts, context_start, parse_symbol, schedule,
)
from .model_catalog import (
    AVAILABLE_MODELS, CHRONOS_MODELS, DEFAULT_MODEL, WEB_DEFAULT_MODEL,
    default_models_config,
)
from .series_models import dataset_short_name
from .timesfm import TIMESFM_KEY, TIMESFM_MODEL, TimesFMForecaster


LOG = logging.getLogger(__name__)
MAX_CHART_BARS = 8_000
MAX_INDICATOR_WARMUP = 1_000
MIN_FORECAST_INPUT_BARS = 32
DEFAULT_SIGNAL_THRESHOLD_BPS = 100
SOURCE_LABELS = {
    "alpaca": "Alpaca · SIP · delayed", "demo": "Demo · synthetic prices", "csv": "Uploaded CSV",
}
Source = Literal["alpaca", "demo", "csv"]
Interval = Literal["1m", "5m", "15m", "1h", "1d"]


class DataSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str
    interval: Interval = "1d"
    source: Source
    adjustment: Literal["split", "raw"] = "split"
    dataset_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value):
        return parse_symbol(value)

    @model_validator(mode="after")
    def require_dataset(self):
        if self.source == "csv" and not self.dataset_id:
            raise ValueError("CSV source requires an uploaded dataset.")
        if self.source == "csv":
            self.adjustment = "raw"
        return self


class HistoryQuery(DataSelection):
    start: date
    end: date
    total_intervals: int | None = Field(default=None, ge=1, le=MAX_CHART_BARS)
    include_indicator_warmup: bool = False

    @model_validator(mode="after")
    def validate_range(self):
        if self.total_intervals is None and self.start > self.end:
            raise ValueError("Start date must be before or equal to the end date.")
        if self.start.year < 1900 or self.end.year > 2100:
            raise ValueError("Choose dates between 1900 and 2100.")
        max_days = {"1m": 27, "5m": 135, "15m": 400, "1h": 900, "1d": 3660}
        if (self.total_intervals is None and self.source != "alpaca"
                and (self.end - self.start).days > max_days[self.interval]):
            raise ValueError("This date range is too large for the selected interval. Use coarser bars.")
        return self


class HistoryRange(BaseModel):
    source: Literal["alpaca", "demo"] = "alpaca"
    interval: Interval
    end: date = Field(ge=ALPACA_HISTORY_START, le=date(2100, 12, 31))
    total_intervals: int | None = Field(default=None, ge=1, le=MAX_CHART_BARS)


class CutoffAdjustment(BaseModel):
    original_cutoff: date | AwareDatetime
    automatic: bool


class ForecastQuery(DataSelection):
    mode: Literal["latest", "replay"] = "replay"
    model_key: str = Field(default=DEFAULT_MODEL, pattern=r"^(kronos-(mini|small|base)|chronos-3-(base|small)|timesfm-3\.0|tuned-[a-f0-9]{32})$")
    cutoff: date | None = None
    as_of: AwareDatetime | None = None
    lookback: int = Field(default=400, ge=MIN_FORECAST_INPUT_BARS)
    allow_short_lookback: bool = False
    horizon: int = Field(default=5, ge=1, le=120)
    buy_threshold_bps: float = Field(default=DEFAULT_SIGNAL_THRESHOLD_BPS, ge=0, le=10000)
    sell_threshold_bps: float = Field(default=DEFAULT_SIGNAL_THRESHOLD_BPS, ge=0, le=10000)
    cutoff_adjustment: CutoffAdjustment | None = None
    sample_count: int = Field(default=1, ge=1, le=20)

    @model_validator(mode="after")
    def validate_cutoff(self):
        if self.mode == "replay" and (self.cutoff is None or not 1900 <= self.cutoff.year <= 2100):
            raise ValueError("Historical replay requires a cutoff date between 1900 and 2100.")
        if self.mode == "latest" and self.cutoff is not None:
            raise ValueError("A cutoff date is only used for historical replay.")
        if self.mode == "replay" and self.as_of is not None:
            raise ValueError("A latest-bar timestamp is only used in latest mode.")
        if self.as_of is not None and not 1900 <= self.as_of.year <= 2100:
            raise ValueError("The latest-bar timestamp must be between 1900 and 2100.")
        if self.cutoff_adjustment is not None and self.mode != "replay":
            raise ValueError("An adjusted cutoff requires Historical replay.")
        model = AVAILABLE_MODELS.get(self.model_key)
        if model and self.lookback > model["context_length"]:
            raise ValueError(f"{model['name']} supports at most {model['context_length']} input bars.")
        return self


def price_move_signal(baseline, close, buy_threshold_bps, sell_threshold_bps):
    if close > baseline and close >= baseline * (1 + buy_threshold_bps / 10_000):
        return "Buy"
    if close < baseline and close <= baseline * (1 - sell_threshold_bps / 10_000):
        return "Sell"
    return "Hold"


def trade_signal(cutoff, target, baseline, forecast, horizon, buy_threshold_bps, sell_threshold_bps):
    """Classify the final predicted close using only information at the cutoff."""
    side = price_move_signal(baseline, forecast, buy_threshold_bps, sell_threshold_bps)
    return {"side": side, "cutoff": cutoff, "target": target, "baseline": baseline, "forecast": forecast,
            "horizon": horizon, "predicted_return": (forecast - baseline) / baseline,
            "buy_threshold_bps": buy_threshold_bps, "sell_threshold_bps": sell_threshold_bps}


def add_forecast_signal(result, request):
    if result and result.get("forecast") and "signal" not in result:
        terminal = result["forecast"][-1]
        result["signal"] = trade_signal(
            result["cutoff"], terminal["timestamp"], terminal["baseline"], terminal["close"], len(result["forecast"]),
            request.get("buy_threshold_bps", DEFAULT_SIGNAL_THRESHOLD_BPS),
            request.get("sell_threshold_bps", DEFAULT_SIGNAL_THRESHOLD_BPS),
        )
    return result


class IndicatorSettings(BaseModel):
    bollinger_period: int = Field(default=20, ge=2, le=200)
    bollinger_deviations: float = Field(default=2, gt=0, le=10)
    macd_fast: int = Field(default=12, ge=1, le=200)
    macd_slow: int = Field(default=26, ge=2, le=200)
    macd_signal: int = Field(default=9, ge=1, le=200)

    @model_validator(mode="after")
    def order_macd_periods(self):
        if self.macd_fast >= self.macd_slow:
            raise ValueError("MACD slow period must be greater than the fast period.")
        return self


class IndicatorQuery(BaseModel):
    settings: IndicatorSettings
    closes: list[FiniteFloat] = Field(min_length=1, max_length=MAX_CHART_BARS)
    warmup: list[FiniteFloat] = Field(default_factory=list, max_length=MAX_INDICATOR_WARMUP)


def indicators(close, settings):
    fast = close.ewm(span=settings.macd_fast, min_periods=settings.macd_fast, adjust=False).mean()
    slow = close.ewm(span=settings.macd_slow, min_periods=settings.macd_slow, adjust=False).mean()
    macd = fast - slow
    signal = macd.ewm(span=settings.macd_signal, min_periods=settings.macd_signal, adjust=False).mean()
    window = close.rolling(settings.bollinger_period)
    mean = window.mean()
    width = window.std(ddof=0) * settings.bollinger_deviations
    return {
        "macd": macd, "signal": signal, "histogram": macd - signal,
        "middle": mean, "upper": mean + width, "lower": mean - width,
    }


def json_series(series):
    return [float(value) if pd.notna(value) else None for value in series]


class KronosForecaster:
    def __init__(self, resolve_model):
        self.resolve_model = resolve_model
        self.predictor = None
        self.model_key = None

    def __call__(self, history, timestamps, model_key, sample_count=1):
        if self.model_key != model_key:
            from model import Kronos, KronosPredictor, KronosTokenizer

            selected = self.resolve_model(model_key)
            self.model_key = None
            self.predictor = None
            model = Kronos.from_pretrained(
                selected.get("checkpoint", selected["model_id"]), revision=selected["model_revision"],
            ).eval()
            tokenizer = KronosTokenizer.from_pretrained(
                selected["tokenizer_id"], revision=selected["tokenizer_revision"],
            ).eval()
            self.predictor = KronosPredictor(model, tokenizer, max_context=selected["context_length"])
            self.model_key = model_key

        # Normalize input (same as KronosPredictor.predict)
        df = history.reset_index(drop=True)
        price_cols = ["open", "high", "low", "close", "volume", "amount"]
        for col in price_cols:
            if col not in df.columns:
                df[col] = 0.0
        x = df[price_cols].values.astype(np.float32)
        x_mean, x_std = np.mean(x, axis=0), np.std(x, axis=0)
        x = (x - x_mean) / (x_std + 1e-5)
        x = np.clip(x, -5, 5)

        from model.kronos import calc_time_stamps
        x_time_df = calc_time_stamps(pd.Series(history.index.tz_convert(NY)))
        y_time_df = calc_time_stamps(pd.Series(timestamps.tz_convert(NY)))
        x_stamp = x_time_df.values.astype(np.float32)
        y_stamp = y_time_df.values.astype(np.float32)

        x = x[np.newaxis, :]
        x_stamp = x_stamp[np.newaxis, :]
        y_stamp = y_stamp[np.newaxis, :]

        # Generate Monte Carlo samples when sample_count > 1
        # top_k=0 disables top-k filtering so temperature sampling produces
        # diverse sample paths; top_p=0.9 keeps nucleus sampling.
        if sample_count > 1:
            samples = self.predictor.generate(
                x, x_stamp, y_stamp, len(timestamps), T=1.0, top_k=0, top_p=0.9,
                sample_count=sample_count, verbose=False, return_samples=True,
            )
            # samples: (batch=1, sample_count, pred_len, n_features)
            samples = samples[0]  # (sample_count, pred_len, n_features)
            close_samples = samples[:, :, 3]  # close is index 3 in price_cols
            medians = np.median(close_samples, axis=0)
            p10s = np.percentile(close_samples, 10, axis=0)
            p90s = np.percentile(close_samples, 90, axis=0)
            # Denormalize
            close_mean, close_std = x_mean[3], x_std[3]
            medians = medians * (close_std + 1e-5) + close_mean
            p10s = p10s * (close_std + 1e-5) + close_mean
            p90s = p90s * (close_std + 1e-5) + close_mean
            return medians, p10s, p90s

        # Single-sample path (existing behavior)
        output = self.predictor.predict(
            df=df,
            x_timestamp=pd.Series(history.index.tz_convert(NY)),
            y_timestamp=pd.Series(timestamps.tz_convert(NY)),
            pred_len=len(timestamps), top_k=1, sample_count=1, verbose=False,
        )
        return output.close.to_numpy(), output.volume.to_numpy(), None, None


class ChronosForecaster:
    """Amazon Chronos-3 forecaster for Stock Market forecasts.

    Runs the Chronos-3 pipeline in a separate Python environment via a subprocess worker.
    """

    def __init__(self, resolve_model):
        self.resolve_model = resolve_model
        self.provider = ChronosProvider()
        self.model_key = None
        self.device = None

    def __call__(self, history, timestamps, model_key):
        selected = self.resolve_model(model_key)
        device, reason = self.provider.runtime(selected.get("device", "auto"))
        if reason:
            raise ResearchError(reason, 503)

        if self.model_key != model_key:
            self.device = device
            self.model_key = model_key

        # Each prediction starts a fresh Chronos worker subprocess.
        with self.provider.session(model_key, self.device, lambda: None) as predict:
            values = history.close.to_numpy(dtype=np.float32)
            medians, p10s, p90s = predict([values], len(timestamps))[0]
            return medians, p10s, p90s


class ResearchService:
    def __init__(self, data_dir=None, market=None, forecaster=None, timesfm=None):
        root = Path(data_dir or os.environ.get("KRONOS_RESEARCH_DIR")
                    or Path(__file__).resolve().parent / ".research")
        root.mkdir(parents=True, exist_ok=True)
        self.market = market or MarketData(root / "research.sqlite3")
        self.forecaster = forecaster or KronosForecaster(self.resolve_model)
        self.chronos_forecaster = ChronosForecaster(self.resolve_model)
        self.timesfm = timesfm or TimesFMForecaster()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kronos-forecast")
        self.origin = os.environ.get("KRONOS_DASHBOARD_URL", "http://127.0.0.1:7070").rstrip("/")
        with closing(self.market.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, request TEXT NOT NULL, state TEXT NOT NULL,
                    result TEXT, error TEXT, updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS tuned_models (
                    id TEXT PRIMARY KEY, metadata TEXT NOT NULL
                );
            """)
        self.root = root.resolve()
        from .experiments import Experiments

        self.experiments = Experiments(self)

    def resolve_model(self, key):
        if key == TIMESFM_KEY:
            reason = self.timesfm.status()
            if reason:
                raise ResearchError(reason, 503)
            return {**TIMESFM_MODEL, "runtime": self.timesfm.backend}
        if key in CHRONOS_MODELS:
            device, reason = ChronosProvider().runtime("auto")
            if reason:
                raise ResearchError(reason, 503)
            return {**CHRONOS_MODELS[key], "runtime": device, "provider": "chronos"}
        if key in AVAILABLE_MODELS:
            return AVAILABLE_MODELS[key]
        with closing(self.market.connect()) as db:
            row = db.execute("SELECT metadata FROM tuned_models WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ResearchError("This model is unavailable.", 404)
        return {**json.loads(row[0]), "checkpoint": str(self.root / "checkpoints" / key)}

    @staticmethod
    def require_published_model(db, key):
        if key in AVAILABLE_MODELS or key == TIMESFM_KEY:
            return
        row = db.execute("SELECT json_extract(metadata, '$.published') FROM tuned_models WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ResearchError("This model is unavailable.", 404)
        if row[0] == 0:
            raise ResearchError("Publish this model in Stock Fine-tune before using it.", 409)

    def tuned_registry(self, key=None):
        with closing(self.market.connect()) as db:
            rows = db.execute("""
                SELECT t.id, t.metadata, e.request, u.filename
                FROM tuned_models AS t
                LEFT JOIN experiments AS e ON e.id=json_extract(t.metadata,'$.model_revision')
                LEFT JOIN uploads AS u ON u.id=json_extract(e.request,'$.dataset_id')
                WHERE (? IS NULL OR t.id=?) ORDER BY t.rowid DESC
            """, (key, key)).fetchall()
        models = []
        for model_key, raw, settings, filename in rows:
            model = json.loads(raw)
            settings = json.loads(settings) if settings else {}
            base = model["base_model"]
            base_model = AVAILABLE_MODELS.get(base, {})
            source = model.get("source") or settings.get("source")
            filename = model.get("dataset_name") or filename or SOURCE_LABELS.get(source)
            short_name = model.get("dataset_short_name") or (dataset_short_name(filename) if source == "csv" and filename
                                                            else model.get("symbol"))
            training = model.get("training", {name: settings.get(name, model.get(name)) for name in (
                "start", "train_end", "validation_end", "test_start", "test_end", "epochs", "batch_size",
                "learning_rate", "seed", "stride",
            )})
            models.append({**model, "key": model_key, "revision": model["model_revision"], "published": model.get("published", True),
                           "base_model": {"key": base, "name": base_model.get("name", base), "revision": base_model.get("model_revision")},
                           "training": training, "dataset_short_name": short_name, "dataset_name": filename,
                           "dataset_id": model.get("dataset_id") or settings.get("dataset_id"), "source": source,
                           "runtime": model.get("training_device")})
        if key is not None:
            if not models:
                raise ResearchError("This fine-tuned model is unavailable.", 404)
            return models[0]
        return models

    def publish_tuned_model(self, key, published):
        with closing(self.market.connect()) as db, db:
            changed = db.execute("UPDATE tuned_models SET metadata=json_set(metadata, '$.published', json(?)) WHERE id=?",
                                 (json.dumps(published), key))
            if not changed.rowcount:
                raise ResearchError("This fine-tuned model is unavailable.", 404)
        return self.tuned_registry(key)

    def delete_tuned_model(self, key):
        if not re.fullmatch(r"tuned-[a-f0-9]{32}", key):
            raise ResearchError("Only fine-tuned models can be deleted.")
        checkpoint = self.root / "checkpoints" / key
        staged = checkpoint.with_name(f".deleting-{key}-{uuid4().hex}")
        moved = False
        try:
            with closing(self.market.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM tuned_models WHERE id=?", (key,)).fetchone() is None:
                    raise ResearchError("This fine-tuned model is unavailable.", 404)
                busy = db.execute("""
                    SELECT 1 FROM runs WHERE state IN ('queued', 'running')
                        AND json_extract(request, '$.model_key') = ?
                    UNION ALL
                    SELECT 1 FROM experiments, json_each(request, '$.model_keys') AS models
                        WHERE state IN ('queued', 'running') AND models.value = ?
                    LIMIT 1
                """, (key, key)).fetchone()
                if busy:
                    raise ResearchError("Wait for jobs using this model to finish before deleting it.", 409)
                if checkpoint.exists() or checkpoint.is_symlink():
                    checkpoint.rename(staged)
                    moved = True
                db.execute("DELETE FROM tuned_models WHERE id=?", (key,))
        except Exception:
            if moved:
                staged.rename(checkpoint)
            raise
        if moved:
            try:
                if staged.is_symlink() or staged.is_file():
                    staged.unlink()
                else:
                    shutil.rmtree(staged)
            except OSError:
                LOG.exception("Could not clean up deleted checkpoint %s", key)
                return {"deleted": key, "storage_removed": False}
        return {"deleted": key, "storage_removed": True}

    def validate_model(self, key, interval, lookback, as_of=None):
        model = self.resolve_model(key)
        if lookback > model["context_length"]:
            raise ResearchError(f"{model['name']} supports at most {model['context_length']} input bars.")
        if model.get("interval", interval) != interval:
            raise ResearchError(f"{model['name']} was trained for the {model['interval']} interval.")
        if as_of is not None and model.get("validation_end") and as_of < date.fromisoformat(model["validation_end"]):
            raise ResearchError(f"{model['name']} has seen data after this forecast cutoff.")
        return model

    def info(self):
        with closing(self.market.connect()) as db:
            tuned = {key: json.loads(metadata) for key, metadata in db.execute("SELECT id, metadata FROM tuned_models WHERE coalesce(json_extract(metadata, '$.published'), 1)")}
        timesfm_status = self.timesfm.status()
        models = {**AVAILABLE_MODELS, **tuned}
        if not timesfm_status:
            models[TIMESFM_KEY] = self.resolve_model(TIMESFM_KEY)
        defaults = default_models_config()
        return {
            "sources": SOURCE_LABELS, "alpaca_ready": self.market.alpaca_ready,
            "alpaca_error": self.market.credential_error,
            "default_source": "alpaca" if self.market.alpaca_ready else "demo",
            "alpaca_history_start": ALPACA_HISTORY_START.isoformat(),
            "demo_end": DEMO_END.isoformat(), "today": self.market.now().tz_convert(NY).date().isoformat(),
            "intervals": list(INTERVALS),
            "default_model": WEB_DEFAULT_MODEL, "default_models": defaults["default_models"],
            "gpu_available": defaults["gpu_available"],
            "recommended_default_models": defaults["recommended_default_models"],
            "default_model_configs": defaults["models"],
            "models": models, "timesfm_status": timesfm_status,
        }

    @staticmethod
    def events(query):
        filename = os.environ.get("KRONOS_EVENTS_CSV")
        if not filename or query.source == "demo":
            return [], None
        try:
            events = []
            with open(filename, encoding="utf-8-sig", newline="") as source:
                rows = csv.DictReader(source)
                if not {"symbol", "date", "type"}.issubset(rows.fieldnames or []):
                    raise ValueError("Event CSV headers are missing.")
                for row in rows:
                    if row["symbol"].strip().upper() != query.symbol:
                        continue
                    day = date.fromisoformat(row["date"])
                    kind = row["type"].strip().lower()
                    if query.start <= day <= query.end and kind in {"earnings", "dividend", "split"}:
                        events.append({"date": day.isoformat(), "type": kind})
            return sorted(events, key=lambda event: event["date"]), None
        except (OSError, ValueError, csv.Error, AttributeError, TypeError):
            return [], "Could not read the configured earnings and corporate-actions CSV."

    def alpaca_bar_counts(self, start, end, interval):
        cutoff = self.market.alpaca_cutoff()
        start = max(start, ALPACA_HISTORY_START)
        end = min(end, cutoff.tz_convert(NY).date())
        if start > end:
            return pd.Series(dtype=int)
        sessions = schedule(start, end)
        return completed_session_bar_counts(sessions, interval, cutoff)

    def history_range(self, query):
        if query.source == "demo":
            first = DEMO_START
            end = min(query.end, DEMO_END)
            if end < first:
                return {"start": query.end.isoformat()}
            cutoff = pd.Timestamp(end, tz=NY) + pd.Timedelta(1, unit="day")
            counts = completed_session_bar_counts(schedule(first, end), query.interval, cutoff)
        else:
            first = ALPACA_HISTORY_START
            counts = self.alpaca_bar_counts(first, query.end, query.interval)
        cumulative = counts.iloc[::-1].cumsum()
        if query.total_intervals is not None:
            enough = cumulative[cumulative >= query.total_intervals]
            start = enough.index[0].date() if not enough.empty else first
            return {"start": start.isoformat()}
        budget = min(ALPACA_PAGE_LIMIT, MAX_CHART_BARS)
        if counts.sum() <= budget:
            return {"start": first.isoformat()}
        earliest = cumulative[cumulative <= budget].index[-1].date()
        return {"start": earliest.isoformat()}

    def history(self, query):
        if query.total_intervals is not None and query.source != "csv":
            bounds = self.history_range(HistoryRange(
                source=query.source, interval=query.interval, end=query.end, total_intervals=query.total_intervals,
            ))
            query = query.model_copy(update={"start": date.fromisoformat(bounds["start"])})
        elif query.source == "alpaca":
            counts = self.alpaca_bar_counts(query.start, query.end, query.interval)
            if counts.sum() > MAX_CHART_BARS:
                raise ResearchError(f"This range spans more than {MAX_CHART_BARS:,} regular-session bars. "
                                    "Choose a later start date or a coarser interval.")
        frame = self.market.bars(
            query.source, query.symbol, query.interval, context_start(query.start, query.interval, 80),
            query.end, query.adjustment, query.dataset_id,
        )
        visible = frame[frame.index.tz_convert(NY).date >= query.start]
        if query.total_intervals is not None:
            visible = visible.tail(query.total_intervals)
        if visible.empty:
            raise ResearchError("No completed bars are available for this range and source.", 404)
        if len(visible) > MAX_CHART_BARS:
            raise ResearchError("Too many bars for one chart. Shorten the range or choose a coarser interval.")
        values = indicators(frame.close.astype(float), IndicatorSettings())
        closes = visible.close
        last = closes.iloc[-1]
        first_day = visible.index[0].tz_convert(NY).date()
        last_day = visible.index[-1].tz_convert(NY).date()
        if query.source == "csv" and query.total_intervals is not None:
            query = query.model_copy(update={"start": first_day})
        expected = sum(
            stamp <= visible.index[-1]
            for _, _, stamp, _ in bar_windows(schedule(first_day, last_day), query.interval)
        ) if query.source != "csv" else None
        if expected is not None:
            expected -= sum(
                stamp < visible.index[0]
                for _, _, stamp, _ in bar_windows(schedule(first_day, first_day), query.interval)
            )
        events, event_error = self.events(query)
        result = {
            "symbol": query.symbol, "interval": query.interval, "source": query.source,
            "source_label": SOURCE_LABELS[query.source], "adjustment": query.adjustment,
            "requested_start": query.start.isoformat(), "requested_end": query.end.isoformat(),
            "first_bar": visible.index[0].isoformat(), "last_bar": visible.index[-1].isoformat(),
            "stats": {
                "bar_count": len(visible), "last_close": float(last),
                "return_pct": float(100 * (last / closes.iloc[0] - 1)),
                "high": float(visible.high.max()), "low": float(visible.low.min()),
                "average_volume": float(visible.volume.mean()), "partial_bars": int(visible.partial.sum()),
                "missing_bars": max(0, expected - len(visible)) if expected is not None else None,
            },
            "bars": bar_records(visible),
            "indicators": {key: json_series(series.loc[visible.index]) for key, series in values.items()},
            "events": events, "event_error": event_error,
        }
        if query.total_intervals is not None:
            result["total_intervals"] = query.total_intervals
        if query.include_indicator_warmup:
            warmup = frame.close.iloc[:len(frame) - len(visible)].tail(MAX_INDICATOR_WARMUP)
            result["indicator_warmup"] = json_series(warmup)
        return result

    def submit(self, query):
        omitted = {"as_of"} if query.as_of is None else set()
        if "cutoff_adjustment" not in query.model_fields_set:
            omitted.add("cutoff_adjustment")
        if not query.allow_short_lookback:
            omitted.add("allow_short_lookback")
        for name in ("buy_threshold_bps", "sell_threshold_bps"):
            if getattr(query, name) == DEFAULT_SIGNAL_THRESHOLD_BPS:
                omitted.add(name)
        if query.sample_count == 1:
            omitted.add("sample_count")
        serialized = query.model_dump_json(exclude=omitted)
        # Preserve existing run IDs when the request uses the original defaults.
        identity = query.model_dump_json(exclude=omitted | {"model_key"}) if query.model_key == DEFAULT_MODEL else serialized
        # Replay requests deduplicate across clients. A latest request refreshes as its possible as-of bar advances.
        period = ""
        if query.mode == "latest" and query.source == "alpaca" and query.as_of is None:
            period = self.market.now().floor("min").isoformat()
        key = hashlib.sha256((identity + period + ":research-v1").encode()).hexdigest()[:32]
        with closing(self.market.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.require_published_model(db, query.model_key)
            model = self.validate_model(query.model_key, query.interval, query.lookback, query.cutoff)
            if model.get("runtime"):
                key = hashlib.sha256(
                    (key + model["model_revision"] + model["runtime"]).encode()
                ).hexdigest()[:32]
            inserted = db.execute(
                """INSERT OR IGNORE INTO runs (id, request, state)
                     VALUES (?, ?, 'queued')""", (key, serialized),
            ).rowcount
            retried = db.execute(
                """UPDATE runs SET state='queued', error=NULL, updated=CURRENT_TIMESTAMP
                     WHERE id=? AND (state='failed' OR
                       (state IN ('queued', 'running') AND updated < datetime('now', '-30 minutes')))""",
                (key,),
            ).rowcount
        if inserted or retried:
            self.worker.submit(self._process, key, query)
        return self.get_run(key)

    def get_run(self, key):
        with closing(self.market.connect()) as db:
            row = db.execute(
                "SELECT request, state, result, error FROM runs WHERE id=?", (key,),
            ).fetchone()
        if row is None:
            raise ResearchError("Forecast run was not found.", 404)
        request, state, result, error = row
        parsed = json.loads(request)
        parsed.setdefault("model_key", DEFAULT_MODEL)
        return {
            "id": key, "state": state, "request": parsed,
            "chart_url": f"{self.origin}/research/runs/{key}",
            "result": add_forecast_signal(json.loads(result), parsed) if result else None, "error": error,
        }

    def recent_runs(self):
        with closing(self.market.connect()) as db:
            rows = db.execute(
                """SELECT id, request, state FROM runs
                     ORDER BY updated DESC, rowid DESC LIMIT 12""",
            ).fetchall()
        return [
            {"id": key, "request": {"model_key": DEFAULT_MODEL} | json.loads(request), "state": state}
            for key, request, state in rows
        ]

    def _process(self, key, query):
        with closing(self.market.connect()) as db, db:
            claimed = db.execute(
                "UPDATE runs SET state='running', updated=CURRENT_TIMESTAMP WHERE id=? AND state='queued'",
                (key,),
            ).rowcount
        if not claimed:
            return
        try:
            result = json.dumps(self.forecast(query), allow_nan=False)
        except Exception as error:
            LOG.exception("Forecast %s failed", key)
            message = str(error) if isinstance(error, ResearchError) else "Kronos could not complete the forecast. Check the server log."
            with closing(self.market.connect()) as db, db:
                db.execute(
                    "UPDATE runs SET state='failed', error=?, updated=CURRENT_TIMESTAMP WHERE id=?",
                    (message, key),
                )
            return
        with closing(self.market.connect()) as db, db:
            db.execute(
                "UPDATE runs SET state='completed', result=?, updated=CURRENT_TIMESTAMP WHERE id=?",
                (result, key),
            )

    def forecast(self, query):
        return self.forecast_result(query, *self.forecast_inputs(query))

    def forecast_bars(self, query, start, end):
        return self.market.bars(query.source, query.symbol, query.interval, start, end, query.adjustment, query.dataset_id)

    def forecast_history(self, query):
        now = self.market.now()
        today = now.tz_convert(NY).date()
        latest = DEMO_END if query.source == "demo" else today
        uploaded = None
        if query.source == "csv":
            uploaded = self.market.uploaded_bars(query.symbol, query.interval, query.dataset_id)
            if query.mode == "latest":
                latest = min(today, uploaded.index[-1].tz_convert(NY).date())
        as_of = pd.Timestamp(query.as_of) if query.as_of is not None else None
        if as_of is not None and as_of > now:
            raise ResearchError("The latest-bar timestamp cannot be in the future.")
        requested_cutoff = as_of.tz_convert(NY).date() if as_of is not None else (query.cutoff or latest)
        if requested_cutoff > today:
            raise ResearchError("A historical cutoff cannot be in the future.")
        if query.source == "demo" and requested_cutoff > DEMO_END:
            raise ResearchError(f"Demo history ends on {DEMO_END.isoformat()}.")
        if uploaded is not None:
            history = uploaded[uploaded.index.tz_convert(NY).date <= requested_cutoff]
        else:
            earliest = DEMO_START if query.source == "demo" else ALPACA_HISTORY_START
            start = max(earliest, context_start(requested_cutoff, query.interval, query.lookback))
            history = self.forecast_bars(query, start, requested_cutoff)
        if as_of is not None:
            history = history.loc[:as_of]
        if uploaded is None:
            for target, count in ((query.lookback, query.lookback - len(history)),
                                  (MIN_FORECAST_INPUT_BARS, 2 * MIN_FORECAST_INPUT_BARS)):
                if len(history) >= target or start <= earliest:
                    break
                # Read the preceding range without moving the cutoff. The second pass covers sparse data.
                previous_day = start - timedelta(days=1)
                start = max(earliest, context_start(previous_day, query.interval, count))
                earlier = self.forecast_bars(query, start, previous_day)
                if not earlier.empty:
                    history = pd.concat([earlier, history]) if not history.empty else earlier
        return history, requested_cutoff, uploaded, today

    def forecast_availability(self, query):
        history, cutoff, uploaded, today = self.forecast_history(query)
        available = len(history)
        suggested_cutoff = None
        if available < MIN_FORECAST_INPUT_BARS:
            if uploaded is not None:
                dates = uploaded.index.tz_convert(NY).date
                usable = dates[dates <= today]
                if len(usable) >= MIN_FORECAST_INPUT_BARS:
                    suggested_cutoff = usable[MIN_FORECAST_INPUT_BARS - 1]
            else:
                earliest = DEMO_START if query.source == "demo" else ALPACA_HISTORY_START
                first = pd.Timestamp(query.as_of) if query.as_of else None
                start = max(earliest, cutoff if first is not None else cutoff + timedelta(days=1))
                # Search a bounded range of later trading sessions for the remaining input bars.
                span = start - context_start(start, query.interval, 2 * MIN_FORECAST_INPUT_BARS)
                end = min(today, DEMO_END, start + span) if query.source == "demo" else min(today, start + span)
                if start <= end:
                    later = self.forecast_bars(query, start, end)
                    if first is not None:
                        later = later[later.index > first]
                    needed = MIN_FORECAST_INPUT_BARS - available
                    if len(later) >= needed:
                        suggested_cutoff = later.index[needed - 1].tz_convert(NY).date()
        return {
            "available_bars": available,
            "minimum_bars": MIN_FORECAST_INPUT_BARS,
            "suggested_cutoff": suggested_cutoff.isoformat() if suggested_cutoff else None,
        }

    def forecast_inputs(self, query):
        history, requested_cutoff, uploaded, today = self.forecast_history(query)
        if len(history) < query.lookback:
            shortfall = f"Found {len(history)} of {query.lookback} input bars through the cutoff."
            if len(history) < MIN_FORECAST_INPUT_BARS:
                minimum = f"Stock forecasts require at least {MIN_FORECAST_INPUT_BARS} input bars."
                if uploaded is not None:
                    dates = uploaded.index.tz_convert(NY).date
                    usable = dates[dates <= today]
                    if len(usable) < MIN_FORECAST_INPUT_BARS:
                        advice = f"This CSV has {len(usable)} bars available as of today. Upload a CSV with more history."
                    else:
                        first_cutoff = usable[MIN_FORECAST_INPUT_BARS - 1].isoformat()
                        advice = (f"Choose a replay cutoff of {first_cutoff} or later." if query.mode == "replay"
                                  else f"Load history with an End date of {first_cutoff} or later and run again.")
                elif query.mode == "replay":
                    advice = "Try a later replay cutoff, a shorter bar interval, or a data source with more history."
                else:
                    advice = "Try a later End date, a shorter bar interval, or a data source with more history."
                raise ResearchError(f"{shortfall} {minimum} {advice}")
            if not query.allow_short_lookback:
                raise ResearchError(
                    f"{shortfall} Set Input bars to {len(history)} or fewer, enable Use available bars, "
                    "or choose a later cutoff."
                )
        history = history.tail(query.lookback)
        cutoff = history.index[-1]
        last_day = cutoff.tz_convert(NY).date()
        candidates = (
            end for _, _, end, _ in bar_windows(
                schedule(last_day, last_day + timedelta(days=max(21, query.horizon * 2))), query.interval,
            ) if end > cutoff
        )
        timestamps = pd.DatetimeIndex([next(candidates) for _ in range(query.horizon)])
        actual = pd.Series(index=timestamps, dtype=float)
        if query.mode == "replay":
            actual = self.forecast_bars(query, last_day, timestamps[-1].tz_convert(NY).date()).close.reindex(timestamps)
        return history, timestamps, json_series(actual), requested_cutoff.isoformat()

    def predict_close(self, history, timestamps, key):
        return self.predict_distribution(history, timestamps, key)[0]

    def predict_distribution(self, history, timestamps, key, sample_count=1):
        if key == TIMESFM_KEY:
            median, p10, p90 = self.timesfm(history.close.to_numpy(), len(timestamps))
            return median, None, p10, p90
        if key in CHRONOS_MODELS:
            medians, p10s, p90s = self.chronos_forecaster(history, timestamps, key)
            return medians, None, p10s, p90s
        result = self.forecaster(history[PRICE_COLUMNS + ["volume"]], timestamps, key, sample_count=sample_count)
        if isinstance(result, tuple) and len(result) == 4:
            projected, volume, lower, upper = result
        elif isinstance(result, tuple) and len(result) == 3:
            projected, lower, upper = result
            volume = None
        else:
            projected = np.asarray(result, dtype=float)
            volume = None
            lower = upper = None
        if projected.shape != (len(timestamps),) or not np.isfinite(projected).all():
            raise ResearchError("The model returned an invalid forecast.", 502)
        return projected, volume, lower, upper

    def forecast_result(self, query, history, timestamps, actual_values, requested_cutoff):
        cutoff = history.index[-1]
        selected = self.validate_model(query.model_key, query.interval, query.lookback)
        if selected.get("validation_last_bar") and cutoff < pd.Timestamp(selected["validation_last_bar"]):
            raise ResearchError("Choose a forecast cutoff after the fine-tuned model's validation period.")
        projected, projected_volume, lower, upper = self.predict_distribution(
            history, timestamps, query.model_key, sample_count=query.sample_count,
        )
        baseline = float(history.close.iloc[-1])
        last_volume = float(history.volume.iloc[-1]) if "volume" in history.columns else 0.0

        # Compute MACD from combined historical + forecasted close prices.
        # MACD needs warmup history; use last 100 closes + forecasted closes.
        hist_closes = history.close.tail(max(50, 26 * 4))
        forecast_closes = pd.Series(projected, index=timestamps)
        all_closes = pd.concat([hist_closes, forecast_closes])
        macd_result = indicators(all_closes, IndicatorSettings())
        macd_series = macd_result["macd"]
        signal_series = macd_result["signal"]
        hist_series = macd_result["histogram"]
        # Slice only the forecast portion (last len(timestamps) values)
        n_hist = len(hist_closes)
        forecast_macd = macd_series.iloc[n_hist:].to_numpy()
        forecast_signal = signal_series.iloc[n_hist:].to_numpy()
        forecast_hist = hist_series.iloc[n_hist:].to_numpy()
        # Replace NaN (from MACD warmup) with None for JSON serialization
        forecast_macd = [None if v != v else float(v) for v in forecast_macd]
        forecast_signal = [None if v != v else float(v) for v in forecast_signal]
        forecast_hist = [None if v != v else float(v) for v in forecast_hist]

        forecast = []
        for i, (stamp, close, observed) in enumerate(zip(timestamps, projected, actual_values, strict=True)):
            vol = None
            if projected_volume is not None and i < len(projected_volume) and projected_volume[i] == projected_volume[i]:
                vol = float(projected_volume[i])
            if vol is None or vol != vol:
                vol = last_volume
            forecast.append({
                "timestamp": stamp.isoformat(), "close": float(close), "volume": vol, "baseline": baseline,
                "actual": observed, "error": float(close - observed) if observed is not None else None,
                "macd": forecast_macd[i] if i < len(forecast_macd) else None,
                "macd_signal": forecast_signal[i] if i < len(forecast_signal) else None,
                "macd_histogram": forecast_hist[i] if i < len(forecast_hist) else None,
            })
        if lower is not None:
            for point, p10, p90 in zip(forecast, lower, upper, strict=True):
                point.update(p10=float(p10), p90=float(p90))
        scored = [bar for bar in forecast if bar["actual"] is not None]
        return {
            "cutoff": cutoff.isoformat(), "requested_cutoff": requested_cutoff,
            "model_name": selected["name"],
            "input_start": history.index[0].isoformat(), "source_label": SOURCE_LABELS[query.source],
            "model": selected["model_id"], "model_revision": selected["model_revision"],
            **({"model_runtime": selected["runtime"]} if selected.get("runtime") else {}),
            "tokenizer": selected.get("tokenizer_id"), "tokenizer_revision": selected.get("tokenizer_revision"),
            "history": bar_records(history), "forecast": forecast,
            "signal": trade_signal(cutoff.isoformat(), forecast[-1]["timestamp"], baseline, forecast[-1]["close"],
                                   len(forecast), query.buy_threshold_bps, query.sell_threshold_bps),
            "score": {
                "comparable_bars": len(scored),
                "model_mae": float(np.mean([abs(bar["error"]) for bar in scored])) if scored else None,
                "baseline_mae": float(np.mean([abs(baseline - bar["actual"]) for bar in scored])) if scored else None,
            },
        }
