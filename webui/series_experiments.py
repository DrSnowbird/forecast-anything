"""Rolling evaluation and output-adapter training for uploaded time series."""

from contextlib import contextmanager
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from pydantic import AwareDatetime, Field, field_validator, model_validator

from .chronos import ChronosProvider
from .series_model_catalog import CHRONOS_MODELS, TIMESFM_KEY, TIMESFM_MODEL
from .market_data import ResearchError
from .series import SeriesSettings, TRADING_DAY, TRADING_DAY_LABEL, forecast_rows
from .series_models import BASE_MODEL, TRAINING_FIELDS, SeriesModelRegistry, dataset_short_name, series_model_name
from .timesfm import TIMESFM_BATCH_SIZE

WINDOW_LIMIT = 256
ADAPTER_VERSION = 1


class SeriesBacktestQuery(SeriesSettings):
    start: AwareDatetime
    end: AwareDatetime
    model_keys: list[str] = Field(default_factory=lambda: [TIMESFM_KEY], min_length=1, max_length=6)
    stride: int = Field(default=5, ge=1, le=100_000)
    seasonal_period: int | None = Field(default=None, ge=2, le=10_000)

    @model_validator(mode="after")
    def valid_test(self):
        if self.start > self.end or not 1900 <= self.start.year <= self.end.year <= 2100:
            raise ValueError("Choose an ordered test period between 1900 and 2100.")
        if len(set(self.model_keys)) != len(self.model_keys):
            raise ValueError("Select each model once.")
        return self


class SeriesFineTuneQuery(SeriesSettings):
    name: str = Field(default="", max_length=70)
    source_path: str | None = Field(default=None, max_length=1024)
    train_start: AwareDatetime
    train_end: AwareDatetime
    validation_end: AwareDatetime
    test_start: AwareDatetime | None = None
    test_end: AwareDatetime | None = None
    stride: int = Field(default=5, ge=1, le=100_000)
    epochs: int = Field(default=8, ge=1, le=100)
    batch_size: int = Field(default=8, ge=1, le=64)
    learning_rate: float = Field(default=.01, gt=0, le=.1)
    seed: int = Field(default=42, ge=0, le=2**32 - 1)

    @field_validator("name", "source_path", mode="before")
    @classmethod
    def strip_name(cls, name):
        return name.strip() if isinstance(name, str) else name

    @model_validator(mode="after")
    def valid_splits(self):
        if not 1900 <= self.train_start.year <= self.validation_end.year <= 2100 or not (
            self.train_start < self.train_end < self.validation_end
        ):
            raise ValueError("Training must precede validation.")
        if self.test_start is not None or self.test_end is not None:
            if self.test_start is None or self.test_end is None or not (
                self.validation_end < self.test_start <= self.test_end and self.test_end.year <= 2100
            ):
                raise ValueError("Provide both held-out dates, after validation.")
        return self


def forecast_context(points, end, query):
    context = points.iloc[end - query.lookback:end]
    if query.missing == "forward-fill":
        context = context.ffill()
    return context.to_numpy(dtype=float)


def rolling_windows(points, query, start, end, *, origin=0, complete=False, after=False, sample=False):
    """Yield start positions of whole target windows from the requested split."""
    first = max(origin + query.lookback, points.index.searchsorted(start, side="right" if after else "left"))
    stop = points.index.searchsorted(end, side="right") - query.horizon + 1
    if first >= stop:
        return [], 0
    # Check gaps in O(1) per window, including leading gaps that can't be forward-filled.
    observed = points.notna().to_numpy()
    missing = np.r_[0, np.cumsum(~observed)]
    windows = []
    for position in range(first, stop, query.stride):
        left = position - query.lookback
        if not observed[left] or (query.missing == "reject" and missing[position] != missing[left]):
            continue
        target_missing = missing[position + query.horizon] - missing[position]
        if target_missing == query.horizon or (complete and target_missing):
            continue
        windows.append(position)
    count = len(windows)
    if sample and count > WINDOW_LIMIT:
        indices = np.linspace(0, count - 1, WINDOW_LIMIT, dtype=int)
        windows = [windows[i] for i in indices]
    return windows, count


def context_scale(values):
    # Keep constant and near-constant contexts usable without dividing by zero.
    return max(float(np.std(values)), abs(float(values[-1])) * 1e-6, 1e-6)


def predict_from_checkpoint(values, base, checkpoint):
    median, lower, upper = base
    if checkpoint is None:
        return base
    shift, log_width = np.asarray(checkpoint["coefficients"], dtype=float)[:, :len(median)]
    center = median + context_scale(values) * shift
    width = np.exp(log_width)
    return center, center + (lower - median) * width, center + (upper - median) * width


def interval_stats(rows):
    if rows.empty:
        return {"scored": 0}
    residual = rows.forecast - rows.actual
    baseline_error = rows.baseline - rows.actual
    result = {"scored": len(rows), "mae": float(residual.abs().mean()),
              "rmse": float(np.sqrt(residual.pow(2).mean())), "bias": float(residual.mean()),
              "baseline_mae": float(baseline_error.abs().mean()),
              "baseline_rmse": float(np.sqrt(baseline_error.pow(2).mean()))}
    bounded = rows.dropna(subset=["p10", "p90"])
    if not bounded.empty:
        result.update(coverage=float(((bounded.p10 <= bounded.actual) & (bounded.actual <= bounded.p90)).mean()),
                      interval_width=float((bounded.p90 - bounded.p10).mean()))
    seasonal = rows.dropna(subset=["seasonal"])
    if not seasonal.empty:
        error = seasonal.seasonal - seasonal.actual
        result.update(seasonal_scored=len(seasonal), seasonal_mae=float(error.abs().mean()),
                      seasonal_model_mae=float((seasonal.forecast - seasonal.actual).abs().mean()),
                      seasonal_rmse=float(np.sqrt(error.pow(2).mean())),
                      seasonal_model_rmse=float(np.sqrt((seasonal.forecast - seasonal.actual).pow(2).mean())))
    return result


class SeriesExperiments:
    def __init__(self, experiments):
        self.jobs = experiments
        self.datasets = experiments.series
        self.registry = SeriesModelRegistry(experiments.market)
        self.chronos = ChronosProvider()

    @property
    def timesfm(self):
        return self.jobs.research.timesfm

    def require_model(self, db, key):
        if key in CHRONOS_MODELS:
            _, reason = self.chronos.runtime(key)
            if reason:
                raise ResearchError(reason, 503)
        else:
            self.registry.require_published(db, key)
            self.jobs.research.resolve_model(TIMESFM_KEY)

    def model_options(self, selection):
        timesfm_status = self.timesfm.status()
        models = self.registry.models_for(selection)
        for model in models:
            if timesfm_status:
                model["unavailable"] = timesfm_status
            elif model.get("runtime", self.timesfm.backend) != self.timesfm.backend:
                model["unavailable"] = f'{model["name"]} requires the {model["runtime"]} TimesFM backend.'
            else:
                model["runtime"] = self.timesfm.backend
        for key, spec in CHRONOS_MODELS.items():
            device, reason = self.chronos.runtime(key)
            models.append({"key": key, "name": spec["name"], "revision": spec["model_revision"],
                           "runtime": device, "unavailable": reason})
        return models

    def model_groups(self, keys, query, cadence, cutoff, *, inclusive):
        groups = {}
        models = []
        for key in keys:
            if key in CHRONOS_MODELS:
                spec = CHRONOS_MODELS[key]
                runtime, reason = self.chronos.runtime(key)
                if reason:
                    raise ResearchError(reason, 503)
                model = {"key": key, "name": spec["name"], "revision": spec["model_revision"], "runtime": runtime}
                provider, checkpoint = key, None
            else:
                provider = TIMESFM_KEY
                try:
                    checkpoint = self.checkpoint(key, query, cadence, cutoff, inclusive=inclusive)
                except ResearchError as error:
                    if len(keys) == 1:
                        raise
                    label = self.registry.get(key)["name"]
                    raise ResearchError(f"{label}: {error}", error.status) from error
                model = {"key": key, "name": checkpoint["name"] if checkpoint else BASE_MODEL["name"],
                         "revision": checkpoint["revision"] if checkpoint else BASE_MODEL["revision"],
                         "runtime": self.timesfm.backend}
            models.append(model)
            groups.setdefault(provider, []).append((model, checkpoint))
        return models, groups

    @contextmanager
    def prediction_session(self, provider, runtime, job):
        if provider == TIMESFM_KEY:
            batch = getattr(self.timesfm, "predict_windows", None)
            if batch:
                yield batch, TIMESFM_BATCH_SIZE
            else:
                yield lambda contexts, horizon: [self.timesfm(context, horizon) for context in contexts], 1
        else:
            with self.chronos.session(provider, runtime, lambda: self.jobs.check_active(job)) as predict:
                yield predict, self.chronos.batch_size

    def checkpoint(self, key, query, cadence, cutoff, *, inclusive):
        if key == TIMESFM_KEY:
            return None
        checkpoint = self.registry.get(key, include_weights=True)
        if checkpoint["version"] != ADAPTER_VERSION or checkpoint["base_revision"] != TIMESFM_MODEL["model_revision"]:
            raise ResearchError("This checkpoint uses an incompatible TimesFM version.")
        if checkpoint["runtime"] != self.timesfm.backend:
            raise ResearchError(f'This checkpoint requires the {checkpoint["runtime"]} TimesFM backend.')
        if any(checkpoint[key] != getattr(query, key)
               for key in ("dataset_id", "timestamp_column", "value_column", "missing")) or checkpoint["cadence"] != cadence:
            raise ResearchError("Use the dataset, target, cadence, and missing-value policy used for training.")
        validation_end = pd.Timestamp(checkpoint["validation_end"])
        if cutoff < validation_end or (inclusive and cutoff == validation_end):
            raise ResearchError("Scored forecasts must start after the model's validation period.")
        if query.horizon > checkpoint["horizon"]:
            raise ResearchError(f'This checkpoint was trained for up to {checkpoint["horizon"]} forecast steps.')
        return checkpoint

    def forecast(self, key, query):
        self.jobs.progress(key, "Preparing shared forecast inputs")
        name, cadence, values, history, actuals, baseline = self.datasets.forecast_inputs(query)
        cutoff = pd.Timestamp(history[-1]["timestamp"])
        models, groups = self.model_groups(query.selected_models, query, cadence, cutoff, inclusive=False)
        fingerprint = self.jobs.snapshot(key, {"history": history,
                                                "actuals": [float(x) if pd.notna(x) else None for x in actuals]})
        completed = 0
        for provider, members in groups.items():
            first = members[0][0]
            self.jobs.progress(key, f"Forecasting with {first['name']}", completed, len(models), unit="models")
            with self.prediction_session(provider, first["runtime"], key) as (predict, _):
                (base,) = predict([values], query.horizon)
            for model, checkpoint in members:
                rows, metrics = forecast_rows(actuals, baseline, predict_from_checkpoint(values, base, checkpoint))
                model.update(forecast=rows, metrics=metrics)
                completed += 1
                self.jobs.progress(key, f"Completed {model['name']}", completed, len(models), unit="models")
        results = [{"model": model["key"], "model_name": model["name"], "model_revision": model["revision"],
                    "model_runtime": model["runtime"], "forecast": model["forecast"], "metrics": model["metrics"]}
                   for model in models]
        result = {"dataset": name, "target": query.value_column, "cadence": cadence_label(cadence),
                  "snapshot_sha256": fingerprint, "history": history}
        return {**result, **results[0]} if len(results) == 1 else {**result, "models": results}

    def predict_windows(self, points, offsets, query, report, predict, batch_size):
        report(0)
        for start in range(0, len(offsets), batch_size):
            positions = offsets[start:start + batch_size]
            contexts = [forecast_context(points, offset, query) for offset in positions]
            forecasts = predict(contexts, query.horizon)
            yield from zip(positions, contexts, forecasts, strict=True)
            report(start + len(positions))

    def backtest(self, key, query):
        self.jobs.progress(key, "Preparing rolling evaluation")
        name, points, cadence = self.datasets.prepare(query)
        models, groups = self.model_groups(query.model_keys, query, cadence, pd.Timestamp(query.start), inclusive=True)
        windows, count = rolling_windows(points, query, query.start, query.end)
        if not count:
            raise ResearchError("No usable test windows. Check the dates, input steps, and missing-value policy.")
        if count > WINDOW_LIMIT:
            stride = int(np.ceil(query.stride * count / WINDOW_LIMIT))
            raise ResearchError(f"{count} test windows exceed the {WINDOW_LIMIT} limit. Try a stride of {stride} or higher.")
        for model in models:
            model["predictions"] = []
        snapshot_start = max(0, windows[0] - max(query.lookback, query.seasonal_period or 0))
        snapshot_end = windows[-1] + query.horizon
        fingerprint = self.jobs.snapshot(key, {
            "timestamp": points.index[snapshot_start:snapshot_end].map(lambda stamp: stamp.isoformat()).tolist(),
            "value": [float(x) if pd.notna(x) else None for x in points.iloc[snapshot_start:snapshot_end]],
        })
        for index, (provider, members) in enumerate(groups.items()):
            first = members[0][0]

            def report(done):
                self.jobs.progress(key, f"Evaluating windows with {first['name']}", index * count + done,
                                   count * len(groups), unit="windows")

            with self.prediction_session(provider, first["runtime"], key) as (predict, batch_size):
                for position, context, base in self.predict_windows(points, windows, query, report, predict, batch_size):
                    self.record_backtest_window(members, points, position, context, base, query)
        for model in models:
            rows = pd.DataFrame(model["predictions"]).dropna(subset=["actual"])
            model["summary"] = interval_stats(rows)
            model["metrics"] = [{"lead": lead, **interval_stats(rows[rows.lead == lead])}
                                for lead in range(1, query.horizon + 1)]
        return {"dataset": name, "target": query.value_column, "cadence": cadence_label(cadence),
                "windows": count, "models": models, "snapshot_sha256": fingerprint}

    @staticmethod
    def record_backtest_window(members, points, position, context, base, query):
        future = points.iloc[position:position + query.horizon]
        cutoff = points.index[position - 1].isoformat()
        for model, checkpoint in members:
            forecast, lower, upper = predict_from_checkpoint(context, base, checkpoint)
            for idx, (stamp, observed) in enumerate(future.items()):
                seasonal = None
                if query.seasonal_period:
                    source = position - query.seasonal_period + idx % query.seasonal_period
                    if source >= 0 and pd.notna(points.iloc[source]):
                        seasonal = float(points.iloc[source])
                model["predictions"].append({
                    "cutoff": cutoff, "timestamp": stamp.isoformat(), "lead": idx + 1,
                    "actual": float(observed) if pd.notna(observed) else None,
                    "forecast": float(forecast[idx]), "baseline": float(context[-1]), "seasonal": seasonal,
                    "p10": float(lower[idx]), "p90": float(upper[idx]),
                })

    def training_windows(self, query, points):
        start = points.index.searchsorted(query.train_start)
        if query.train_start < points.index[0] or query.validation_end > points.index[-1]:
            raise ResearchError("Training and validation must fall within the dataset.")
        train, train_count = rolling_windows(points, query, query.train_start, query.train_end, origin=start,
                                             complete=True, sample=True)
        validation, val_count = rolling_windows(points, query, query.train_end, query.validation_end, origin=start,
                                                complete=True, after=True, sample=True)
        counts = {"train_windows": len(train), "validation_windows": len(validation),
                  "available_train_windows": train_count, "available_validation_windows": val_count}
        if query.test_start is not None:
            if query.test_end > points.index[-1]:
                raise ResearchError("The held-out period must fall within the dataset.")
            _, counts["test_windows"] = rolling_windows(points, query, query.test_start, query.test_end)
        counts["window_limit"] = WINDOW_LIMIT
        issue = None
        if len(train) < 2:
            issue = "Need at least two usable training windows. Extend training or reduce input steps, horizon, or stride."
        elif not validation:
            issue = "Need at least one usable validation window. Extend validation or reduce the horizon."
        elif counts.get("test_windows") == 0:
            issue = "The held-out period has no usable windows. Extend the test period or reduce the horizon."
        elif counts.get("test_windows", 0) > WINDOW_LIMIT:
            issue = f"The held-out period exceeds {WINDOW_LIMIT} windows. Increase stride or shorten the test period."
        counts.update(ready=issue is None, issue=issue)
        return train, validation, counts

    def preview(self, query):
        _, points, _ = self.datasets.prepare(query)
        return self.training_windows(query, points)[2]

    def finetune(self, key, query):
        self.jobs.progress(key, "Preparing chronological splits")
        name, points, cadence = self.datasets.prepare(query)
        train, validation, counts = self.training_windows(query, points)
        if not counts["ready"]:
            raise ResearchError(counts["issue"])
        first, last = train[0] - query.lookback, validation[-1] + query.horizon
        fingerprint = self.jobs.snapshot(key, {
            "time_steps": points.index[first:last].map(lambda stamp: stamp.isoformat()).tolist(),
            "values": [float(x) if pd.notna(x) else None for x in points.iloc[first:last]],
            "train_offsets": [i - first for i in train], "validation_offsets": [i - first for i in validation],
        })
        self.jobs.progress(key, "Loading TimesFM checkpoint")
        if hasattr(self.timesfm, "load"):
            self.timesfm.load()
        samples = []
        with self.prediction_session(TIMESFM_KEY, self.timesfm.backend, key) as (predict, batch_size):
            for label, offsets in (("training", train), ("validation", validation)):
                def report(done):
                    self.jobs.progress(key, f"Preparing {label} predictions", done, len(offsets), unit="windows")

                for offset, context, (median, p10, p90) in self.predict_windows(
                    points, offsets, query, report, predict, batch_size,
                ):
                    scale = context_scale(context)
                    actual = points.iloc[offset:offset + query.horizon].to_numpy()
                    samples.append((np.stack((p10 - median, np.zeros_like(median), p90 - median)) / scale,
                                    (actual - median) / scale))

        def epoch_progress(done, curve):
            self.jobs.progress(key, "Fitting the TimesFM output adapter", done, query.epochs,
                               {"training_curve": curve}, unit="epochs")

        coefficients, curve = fit_adapter(query, samples, len(train), epoch_progress)
        self.jobs.progress(key, "Saving the best validation checkpoint", query.epochs, query.epochs, unit="epochs")
        model_key = "series-tuned-" + key
        short_name = dataset_short_name(name)
        model_name = series_model_name(short_name, query.name)
        best = min(curve, key=lambda row: row["validation_loss"])
        checkpoint = {**query.model_dump(include={"dataset_id", "timestamp_column", "value_column", "missing",
                                                  "lookback", "horizon", "validation_end"}, mode="json"),
                      "key": model_key, "name": model_name, "label": query.name, "version": ADAPTER_VERSION,
                      "cadence": cadence, "base_model": BASE_MODEL, "base_revision": BASE_MODEL["revision"],
                      "revision": key, "runtime": self.timesfm.backend, "coefficients": coefficients,
                      "created_at": datetime.now(timezone.utc).isoformat(), "dataset_name": name,
                      "dataset_short_name": short_name, "source_path": query.source_path or None,
                      "training": query.model_dump(include=set(TRAINING_FIELDS), mode="json"), "windows": counts,
                      "snapshot_sha256": fingerprint, "best_epoch": best["epoch"],
                      "validation_loss": best["validation_loss"]}
        result = {"model_key": model_key, "model_name": model_name, "dataset": name, "target": query.value_column,
                  "cadence": cadence_label(cadence), "snapshot_sha256": fingerprint, "windows": counts,
                  "training_curve": curve}
        return result, checkpoint


def cadence_label(cadence):
    return TRADING_DAY_LABEL if cadence == TRADING_DAY else cadence


def fit_adapter(query, samples, split, progress):
    import torch

    quantiles, targets = zip(*samples)
    quantiles = torch.from_numpy(np.stack(quantiles))
    targets = torch.from_numpy(np.stack(targets))
    levels = torch.tensor([.1, .5, .9], dtype=quantiles.dtype).view(1, 3, 1)
    parameters = torch.nn.Parameter(torch.zeros((2, query.horizon), dtype=quantiles.dtype))
    optimizer = torch.optim.Adam([parameters], lr=query.learning_rate)
    generator = torch.Generator().manual_seed(query.seed)

    def loss(indices):
        error = targets[indices, None] - parameters[0] - quantiles[indices] * parameters[1].clamp(-4, 4).exp()
        return torch.maximum(levels * error, (levels - 1) * error).mean()

    validation = slice(split, None)
    train = slice(0, split)
    with torch.no_grad():
        best_loss = float(loss(validation))
        curve = [{"epoch": 0, "train_loss": float(loss(train)), "validation_loss": best_loss}]
        best = parameters.detach().clone()
    progress(0, curve)
    for epoch in range(1, query.epochs + 1):
        for indices in torch.randperm(split, generator=generator).split(query.batch_size):
            optimizer.zero_grad()
            loss(indices).backward()
            optimizer.step()
        with torch.no_grad():
            current = float(loss(validation))
            curve.append({"epoch": epoch, "train_loss": float(loss(train)), "validation_loss": current})
            if current < best_loss:
                best_loss, best = current, parameters.detach().clone()
        progress(epoch, curve)
    best[1].clamp_(-4, 4)
    return best.tolist(), curve
