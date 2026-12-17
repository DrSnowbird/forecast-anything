"""CSV ingestion and single-target time-series forecasts with TimesFM."""

import csv
import io
from contextlib import closing
from datetime import timedelta
from typing import Literal
from uuid import uuid4

import numpy as np
import pandas as pd
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from .market_data import NY, PRICE_COLUMNS, ResearchError, schedule
from .series_model_catalog import TIMESFM_KEY, TIMESFM_MODEL

MAX_SERIES_ROWS = 100_000
TRADING_DAY = "us-trading-day"
TRADING_DAY_LABEL = "US trading days"
FREQUENCIES = {
    "minute": "min", "5minute": "5min", "15minute": "15min", "hour": "h", "day": "D",
    "week": "7D", "month-start": "MS", "month-end": "ME", "quarter-end": "QE", "year-end": "YE",
}


class SeriesSelection(BaseModel):
    dataset_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    timestamp_column: str
    value_column: str
    cadence: str = "auto"
    missing: Literal["reject", "forward-fill"] = "reject"

    @model_validator(mode="after")
    def distinct_columns(self):
        if self.timestamp_column == self.value_column:
            raise ValueError("Pick different timestamp and target columns.")
        if self.cadence not in {"auto", TRADING_DAY, *FREQUENCIES}:
            raise ValueError("Choose a supported cadence.")
        return self


class SeriesSettings(SeriesSelection):
    lookback: int = Field(default=128, ge=32, le=TIMESFM_MODEL["context_length"])
    horizon: int = Field(default=12, ge=1, le=TIMESFM_MODEL["max_horizon"])


class SeriesQuery(SeriesSettings):
    mode: Literal["latest", "replay"] = "latest"
    cutoff: AwareDatetime | None = None
    model_key: str = TIMESFM_KEY
    model_keys: list[str] | None = Field(default=None, min_length=1, max_length=6)

    @model_validator(mode="after")
    def required_cutoff(self):
        if (self.mode == "replay") != (self.cutoff is not None):
            raise ValueError("Supply a cutoff for historical replay.")
        if self.model_keys is not None and len(set(self.model_keys)) != len(self.model_keys):
            raise ValueError("Select each model once.")
        return self

    @property
    def selected_models(self):
        return self.model_keys if self.model_keys is not None else [self.model_key]


def trading_grid(index, date_only):
    dates = index.tz_localize(None).normalize() if date_only else index.tz_convert(NY).tz_localize(None).normalize()
    if dates.has_duplicates:
        return None
    sessions = schedule(dates[0].date(), dates[-1].date())
    closes = pd.DatetimeIndex(sessions["market_close"])
    if date_only:
        positions = sessions.index.get_indexer(dates)
        if (positions < 0).any():
            return None
        return closes.take(positions), closes
    if not index.isin(closes).all():
        return None
    return index, closes


class SeriesDatasets:
    def __init__(self, market):
        self.market = market
        with closing(market.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS series_datasets (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, data BLOB NOT NULL
            )""")

    @staticmethod
    def read(content):
        try:
            header = next(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
            if len(header) < 2 or len(set(header)) != len(header) or any(not name.strip() for name in header):
                raise ResearchError("Use at least two columns with unique, nonempty headers.")
            frame = pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False, nrows=MAX_SERIES_ROWS + 1)
        except (UnicodeError, ValueError, csv.Error, StopIteration) as error:
            raise ResearchError("Could not read this UTF-8 CSV.") from error
        if len(frame) < 2 or len(frame) > MAX_SERIES_ROWS:
            raise ResearchError(f"Upload between 2 and {MAX_SERIES_ROWS:,} rows.")
        return frame

    def upload(self, name, content):
        frame = self.read(content)
        key = uuid4().hex
        with closing(self.market.connect()) as db, db:
            db.execute("INSERT INTO series_datasets VALUES (?, ?, ?)", (key, name[:255], content))
        return self.describe(key, name[:255], frame)

    @staticmethod
    def describe(key, name, frame):
        return {"dataset_id": key, "name": name, "columns": list(frame.columns),
                "rows": len(frame), "preview": frame.head(5).values.tolist()}

    def load(self, key):
        with closing(self.market.connect()) as db:
            record = db.execute("SELECT name, data FROM series_datasets WHERE id=?", (key,)).fetchone()
        if record is None:
            raise ResearchError("This time-series dataset was not found.", 404)
        return record[0], self.read(record[1])

    def prepare(self, selection):
        name, frame = self.load(selection.dataset_id)
        if selection.timestamp_column not in frame or selection.value_column not in frame:
            raise ResearchError("The selected columns are missing from the CSV.")
        timestamp_text = frame[selection.timestamp_column].str.strip()
        stamps = pd.DatetimeIndex(pd.to_datetime(timestamp_text, utc=True, errors="coerce", format="mixed"))
        if stamps.hasnans or ((stamps.year < 1900) | (stamps.year > 2100)).any():
            raise ResearchError("Use valid ISO dates or timestamps between 1900 and 2100.")
        if stamps.has_duplicates:
            raise ResearchError("The timestamp column has duplicate values.")
        raw = frame[selection.value_column].str.strip()
        values = pd.to_numeric(raw.mask(raw.eq("")), errors="coerce")
        if not np.isfinite(values[raw.ne("")]).all():
            raise ResearchError("Use a numeric target column. Blank cells are treated as missing.")
        values = pd.Series(values.to_numpy(dtype=float), index=stamps).sort_index()
        if selection.cadence in {"auto", TRADING_DAY}:
            date_only = timestamp_text.str.fullmatch(r"\d{4}-\d{2}-\d{2}").all()
            stock_columns = {*PRICE_COLUMNS, "volume"}.issubset(frame.columns)
            if selection.cadence == TRADING_DAY or (len(values) >= 3 and (stock_columns or not date_only)):
                trading = trading_grid(values.index, date_only)
                if trading is not None:
                    observations, grid = trading
                    if selection.cadence == TRADING_DAY or stock_columns or len(values) >= .8 * len(grid):
                        return name, values.set_axis(observations).reindex(grid), TRADING_DAY
                if selection.cadence == TRADING_DAY:
                    raise ResearchError("Use US trading dates or US market-close timestamps for this cadence.")
        if selection.cadence == "auto":
            frequency = pd.infer_freq(values.index) if len(values) >= 3 else None
            if not frequency:
                raise ResearchError("Could not infer the cadence. Choose an interval, or select US trading days for daily stock data.")
        else:
            frequency = FREQUENCIES[selection.cadence]
        offset = pd.tseries.frequencies.to_offset(frequency)
        if isinstance(offset, pd.tseries.offsets.Tick) and (
            (values.index[-1] - values.index[0]) // pd.Timedelta(offset) >= MAX_SERIES_ROWS
        ):
            raise ResearchError("The selected cadence creates too many time steps. Choose a coarser cadence.")
        grid = pd.date_range(values.index[0], values.index[-1], freq=offset)
        if not values.index.isin(grid).all():
            raise ResearchError("Some timestamps fall off the selected cadence.")
        return name, values.reindex(grid), offset.freqstr

    def preview(self, selection):
        name, points, cadence = self.prepare(selection)
        cutoff = points.index[min(len(points) - 1, max(0, int(len(points) * .8) - 1))]
        return {"name": name, "cadence": TRADING_DAY_LABEL if cadence == TRADING_DAY else cadence,
                "rows": len(points), "missing": int(points.isna().sum()),
                "start": points.index[0].isoformat(), "end": points.index[-1].isoformat(),
                "suggested_cutoff": cutoff.isoformat(),
                "suggested_train_end": points.index[max(0, int(len(points) * .6) - 1)].isoformat(),
                "suggested_test_start": points.index[min(len(points) - 1, int(len(points) * .8))].isoformat()}

    def forecast_inputs(self, query):
        name, points, cadence = self.prepare(query)
        cutoff = pd.Timestamp(query.cutoff) if query.cutoff else points.index[-1]
        if cutoff > points.index[-1]:
            raise ResearchError("The replay cutoff falls after your data.")
        history = points.loc[:cutoff].tail(query.lookback)
        if len(history) < 32:
            raise ResearchError("At least 32 time steps are needed before the cutoff.")
        observed = history.notna()
        if not observed.any() or (query.missing == "reject" and not observed.all()):
            raise ResearchError("The input window has gaps. Shorten the window or choose forward fill.")
        if query.missing == "forward-fill":
            history = history.ffill().dropna()
        if len(history) < 32:
            raise ResearchError("At least 32 time steps are needed after trimming leading gaps.")
        if cadence == TRADING_DAY:
            next_day = history.index[-1].tz_convert(NY).date() + timedelta(days=1)
            dates = pd.DatetimeIndex(schedule(
                next_day, next_day + timedelta(days=max(21, query.horizon * 3)),
            )["market_close"])
            dates = dates[:query.horizon]
        else:
            dates = pd.date_range(history.index[-1], periods=query.horizon + 1, freq=cadence)[1:]
        actuals = points.reindex(dates) if query.mode == "replay" else pd.Series(np.nan, index=dates)
        baseline = float(history.iloc[-1])
        context = [{"timestamp": stamp.isoformat(), "value": float(number), "filled": not bool(observed.loc[stamp])}
                   for stamp, number in history.items()]
        return name, cadence, history.to_numpy(), context, actuals, baseline


def forecast_rows(actuals, baseline, distribution):
    forecast, lower, upper = distribution
    rows = [{"timestamp": stamp.isoformat(), "value": float(value), "p10": float(p10), "p90": float(p90),
             "baseline": baseline, "actual": float(actual) if pd.notna(actual) else None}
            for stamp, value, p10, p90, actual in zip(actuals.index, forecast, lower, upper, actuals, strict=True)]
    matched = actuals.notna().to_numpy()
    metrics = {"scored": int(matched.sum())}
    if matched.any():
        actual = actuals.to_numpy()[matched]
        error = forecast[matched] - actual
        metrics.update(mae=float(np.abs(error).mean()), rmse=float(np.sqrt(np.square(error).mean())),
                       baseline_mae=float(np.abs(baseline - actual).mean()),
                       coverage=float(((actual >= lower[matched]) & (actual <= upper[matched])).mean()))
    return rows, metrics
