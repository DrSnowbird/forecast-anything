"""US equity bar sources and exchange-session handling."""

import hashlib
import io
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
import pandas as pd
import pandas_market_calendars as calendars
import requests


NY = "America/New_York"
INTERVALS = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": None}
PRICE_COLUMNS = ["open", "high", "low", "close"]
BAR_COLUMNS = PRICE_COLUMNS + ["volume", "partial"]
SYMBOL = re.compile(r"[A-Z][A-Z0-9.\-]{0,14}")
DEMO_START = date(2023, 1, 3)
DEMO_END = date(2025, 12, 31)
PROJECT_ROOT = Path(__file__).resolve().parents[1]
ALPACA_DATA_URL = "https://data.alpaca.markets/v2/stocks/bars"
ALPACA_HISTORY_START = date(2016, 1, 1)
ALPACA_PAGE_LIMIT = 10_000
ALPACA_HOSTS = {"data.alpaca.markets", "paper-api.alpaca.markets", "api.alpaca.markets"}
SYMBOLS = {
    "AAPL": "Apple Inc.", "AMZN": "Amazon", "GOOGL": "Alphabet",
    "META": "Meta Platforms", "MSFT": "Microsoft", "NVDA": "Nvidia",
    "QQQ": "Invesco QQQ", "SPY": "SPDR S&P 500 ETF", "TSLA": "Tesla",
}


class ResearchError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def alpaca_credentials(directory):
    env_key = os.environ.get("APCA_API_KEY_ID", "").strip()
    env_secret = os.environ.get("APCA_API_SECRET_KEY", "").strip()
    if env_key and env_secret:
        return env_key, env_secret

    for filename in (".secret", ".secrets"):
        try:
            contents = (directory / filename).read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError):
            raise ResearchError(f"Could not read the Alpaca credentials file {filename}.", 503) from None
        break
    else:
        return None, None

    fields = {}
    required = {"endpoint", "key", "secret"}
    for number, raw in enumerate(contents.splitlines(), start=1):
        line = raw.partition("#")[0].strip()
        if not line:
            continue
        label, separator, value = line.partition(":")
        label, value = label.strip().casefold(), value.strip()
        if not separator or label not in required or label in fields or not value:
            raise ResearchError(f"Invalid Alpaca credentials entry in {filename} on line {number}.", 503)
        fields[label] = value
    if fields.keys() != required:
        raise ResearchError(f"{filename} must contain Endpoint, Key, and Secret.", 503)

    try:
        endpoint = urlsplit(fields["endpoint"])
        valid = (endpoint.scheme == "https" and endpoint.hostname in ALPACA_HOSTS
                 and endpoint.username is None and endpoint.port in (None, 443)
                 and not endpoint.query and not endpoint.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise ResearchError(f"Use an official HTTPS Alpaca endpoint in {filename}.", 503)
    if any(not value.isascii() or not value.isprintable() or any(char.isspace() for char in value)
           for value in (fields["key"], fields["secret"])):
        raise ResearchError(f"Invalid key or secret format in {filename}.", 503)
    return fields["key"], fields["secret"]


def parse_symbol(value):
    symbol = value.strip().upper() if isinstance(value, str) else ""
    if not SYMBOL.fullmatch(symbol):
        raise ResearchError("Enter a valid US equity ticker.")
    return symbol


@lru_cache(maxsize=64)
def schedule(start, end):
    return calendars.get_calendar("NYSE").schedule(start_date=start, end_date=end)


def bar_windows(sessions, interval):
    """Return right-labeled windows, anchored to the regular session open."""
    step = INTERVALS[interval]
    for day, opening, closing in sessions[["market_open", "market_close"]].itertuples():
        if step is None:
            yield day.date(), opening, closing, False
            continue
        duration = pd.Timedelta(step, unit="min")
        for left in pd.date_range(opening, closing, freq=duration, inclusive="left"):
            right = min(left + duration, closing)
            yield day.date(), left, right, right - left < duration


def completed_session_bar_counts(sessions, interval, cutoff):
    opening, closing = sessions["market_open"], sessions["market_close"]
    complete = closing <= cutoff
    step = INTERVALS[interval]
    if step is None:
        return complete.astype(int)
    minute = pd.Timedelta(1, unit="min")
    elapsed = (closing.clip(upper=cutoff) - opening).clip(lower=pd.Timedelta(0)) // minute
    short_final_bar = ((closing - opening) // minute) % step != 0
    return elapsed // step + (complete & short_final_bar)


def empty_bars():
    return pd.DataFrame(columns=BAR_COLUMNS, index=pd.DatetimeIndex([], tz="UTC", name="timestamp"))


def frame_from_records(records):
    if not records:
        return empty_bars()
    frame = pd.DataFrame(records)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    return frame.set_index("timestamp")[BAR_COLUMNS].sort_index()


def bar_records(frame):
    return [
        {"timestamp": stamp.isoformat(), "open": float(o), "high": float(h),
         "low": float(l), "close": float(c), "volume": float(v), "partial": bool(partial)}
        for stamp, o, h, l, c, v, partial in frame[BAR_COLUMNS].itertuples()
    ]


def demo_bars(symbol, sessions, interval):
    seed = int.from_bytes(hashlib.sha256(symbol.encode()).digest()[:2], "big")
    records = []
    for day, left, right, short_window in bar_windows(sessions, interval):
        if not DEMO_START <= day <= DEMO_END:
            continue
        # Generate each bar solely from its own timestamps so overlapping requests agree.
        index = (day - DEMO_START).days
        start = (left.tz_convert(NY).hour * 60 + left.minute - 570) / 390
        length = (right - left).total_seconds() / 23400
        drift = 100 + seed % 90 + 0.065 * index + 9 * np.sin(index / 37 + seed)
        o = drift + np.sin(index * 1.7 + 6 * start)
        c = drift + np.sin(index * 1.7 + 6 * (start + length)) + 0.6 * length
        spread = 0.08 + 0.9 * length
        records.append({
            "timestamp": right, "open": o, "high": max(o, c) + spread,
            "low": min(o, c) - spread, "close": c,
            "volume": round(22_000_000 * length * (1.2 + 0.18 * np.cos(index + start))),
            "partial": short_window,
        })
    return frame_from_records(records)


class MarketData:
    CACHE_SECONDS = 6 * 3600

    def __init__(self, database, http=None, now=None, credentials_dir=PROJECT_ROOT):
        self.database = database
        self.http = http or requests
        self.now = now or (lambda: pd.Timestamp.now(tz="UTC"))
        self.credential_error = None
        try:
            self.key, self.secret = alpaca_credentials(credentials_dir)
        except ResearchError as error:
            self.key = self.secret = None
            self.credential_error = str(error)
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS session_cache (
                    symbol TEXT, day TEXT, adjustment TEXT, fetched REAL, bars TEXT,
                    PRIMARY KEY (symbol, day, adjustment)
                );
                CREATE TABLE IF NOT EXISTS daily_bars_cache (
                    symbol TEXT, interval TEXT, adjustment TEXT, date TEXT,
                    bars TEXT, fetched REAL,
                    PRIMARY KEY (symbol, interval, adjustment, date)
                );
                CREATE TABLE IF NOT EXISTS uploads (
                    id TEXT PRIMARY KEY, symbol TEXT, interval TEXT, bars TEXT
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            if "filename" not in {column[1] for column in db.execute("PRAGMA table_info(uploads)")}:
                db.execute("ALTER TABLE uploads ADD COLUMN filename TEXT")

    def connect(self):
        return sqlite3.connect(self.database, timeout=20)

    @property
    def alpaca_ready(self):
        return bool(self.key and self.secret)

    def alpaca_cutoff(self):
        return self.now() - pd.Timedelta(16, unit="min")

    # ------------------------------------------------------------------
    # Daily-bars cache: stores already-aggregated interval bars per date
    # so repeated requests for the same range avoid re-downloading and
    # re-aggregating from the external vendor.
    # ------------------------------------------------------------------
    def _cached_daily_bars(self, symbol, interval, adjustment, dates):
        """Return {date_iso: [bar_records, ...]} for dates already in cache."""
        if not dates:
            return {}
        first, last = dates[0].isoformat(), dates[-1].isoformat()
        with closing(self.connect()) as db:
            rows = db.execute(
                """SELECT date, bars FROM daily_bars_cache
                   WHERE symbol=? AND interval=? AND adjustment=?
                     AND date BETWEEN ? AND ?
                     AND fetched > ?""",
                (symbol, interval, adjustment, first, last,
                 time.time() - self.CACHE_SECONDS),
            ).fetchall()
        return {date_str: json.loads(payload) for date_str, payload in rows}

    def _store_daily_bars(self, symbol, interval, adjustment, date_str, bars_records):
        """Persist aggregated interval bars for a single date."""
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT OR REPLACE INTO daily_bars_cache
                   (symbol, interval, adjustment, date, bars, fetched)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (symbol, interval, adjustment, date_str,
                 json.dumps(bars_records), time.time()),
            )

    def store_csv(self, content, symbol, interval, filename=None):
        symbol = parse_symbol(symbol)
        if interval not in INTERVALS:
            raise ResearchError("Choose a supported interval for this CSV.")
        try:
            frame = pd.read_csv(io.BytesIO(content))
        except (UnicodeError, ValueError, pd.errors.ParserError) as error:
            raise ResearchError("Could not read this CSV.") from error
        name = next((name for name in ("timestamp", "timestamps", "date") if name in frame), None)
        if not name or not set(PRICE_COLUMNS).issubset(frame):
            raise ResearchError("CSV requires a timestamp column and open, high, low, and close.")
        if frame.empty or len(frame) > 100_000:
            raise ResearchError("CSV must contain between 1 and 100,000 bars.")
        try:
            timestamps = frame.pop(name).astype(str)
            if interval == "1d" and timestamps.str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
                days = pd.to_datetime(timestamps)
                sessions = schedule(days.min().date(), days.max().date())
                frame.index = pd.DatetimeIndex(days.map(sessions["market_close"]), name="timestamp")
            else:
                frame.index = pd.DatetimeIndex(
                    [self.csv_timestamp(value) for value in timestamps], name="timestamp",
                )
        except (ValueError, TypeError) as error:
            raise ResearchError("CSV contains invalid timestamps.") from error
        if frame.index.hasnans or frame.index.has_duplicates:
            raise ResearchError("CSV timestamps must be unique and match trading days for date-only data.")
        if "volume" not in frame:
            raise ResearchError("CSV requires a volume column in shares.")
        frame[PRICE_COLUMNS + ["volume"]] = frame[PRICE_COLUMNS + ["volume"]].apply(
            pd.to_numeric, errors="coerce",
        )
        numbers = frame[PRICE_COLUMNS + ["volume"]].to_numpy()
        if not np.isfinite(numbers).all() or (frame[PRICE_COLUMNS] <= 0).any().any() or (frame.volume < 0).any():
            raise ResearchError("CSV prices must be positive numbers and volume must be nonnegative.")
        if ((frame.high < frame[["open", "close"]].max(axis=1)) |
                (frame.low > frame[["open", "close"]].min(axis=1))).any():
            raise ResearchError("CSV contains inconsistent OHLC prices.")
        frame["partial"] = False
        frame = frame.sort_index()
        upload_id = uuid.uuid4().hex
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO uploads (id, symbol, interval, bars, filename) VALUES (?, ?, ?, ?, ?)",
                       (upload_id, symbol, interval, json.dumps(bar_records(frame)), filename[:255] if filename else None))
        return {
            "dataset_id": upload_id, "symbol": symbol, "interval": interval, "rows": len(frame),
            "start": frame.index[0].tz_convert(NY).date().isoformat(),
            "end": frame.index[-1].tz_convert(NY).date().isoformat(),
        }

    def upload_name(self, dataset_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT filename FROM uploads WHERE id=?", (dataset_id,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def csv_timestamp(value):
        timestamp = pd.Timestamp(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.tz_localize(NY, ambiguous="NaT", nonexistent="NaT")
        return timestamp.tz_convert("UTC")

    def uploaded_bars(self, symbol, interval, dataset_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT symbol, interval, bars FROM uploads WHERE id = ?", (dataset_id,)).fetchone()
        if not row or row[:2] != (symbol, interval):
            raise ResearchError("Upload a CSV for this symbol and interval first.", 404)
        return frame_from_records(json.loads(row[2]))

    def bars(self, source, symbol, interval, start, end, adjustment="split", dataset_id=None):
        if source == "csv":
            frame = self.uploaded_bars(symbol, interval, dataset_id)
            dates = frame.index.tz_convert(NY).date
            return frame[(dates >= start) & (dates <= end)]
        if source == "demo":
            start, end = max(start, DEMO_START), min(end, DEMO_END)
            return demo_bars(symbol, schedule(start, end), interval) if start <= end else empty_bars()
        if source != "alpaca":
            raise ResearchError("Choose a supported data source.")
        if not self.alpaca_ready:
            raise ResearchError(
                self.credential_error or "Alpaca credentials are missing. Choose Demo or upload a CSV.", 503,
            )
        limit = self.alpaca_cutoff()
        start, end = max(start, ALPACA_HISTORY_START), min(end, limit.tz_convert(NY).date())
        if start > end:
            return empty_bars()
        sessions = schedule(start, end)
        if sessions.empty:
            return empty_bars()

        # --- Daily-bars cache: return cached interval bars, download only missing dates ---
        session_dates = [s.date() for s in sessions.index]
        cached = self._cached_daily_bars(symbol, interval, adjustment, session_dates)
        missing_dates = [d for d in session_dates if d.isoformat() not in cached]

        if missing_dates:
            # Download 1-minute data only for missing trading days, in batches.
            missing_sessions = sessions[sessions.index.map(lambda ts: ts.date() in missing_dates)]
            minutes = self.alpaca_minutes(symbol, missing_sessions, adjustment, limit)
            if minutes:
                aggregated = self.aggregate_minutes(minutes, missing_sessions, interval, limit)
                for date_str, group in aggregated.groupby(aggregated.index.tz_convert(NY).date):
                    self._store_daily_bars(
                        symbol, interval, adjustment, date_str.isoformat(),
                        bar_records(group),
                    )
        # Re-read cache to include newly stored entries (simpler than merging manually)
        cached = self._cached_daily_bars(symbol, interval, adjustment, session_dates)

        # Merge all cached daily bars into one frame, ordered by timestamp.
        all_records = []
        for date_str in sorted(cached):
            all_records.extend(cached[date_str])
        return frame_from_records(all_records)

    def alpaca_minutes(self, symbol, sessions, adjustment, limit):
        first, last = sessions.index[0].date().isoformat(), sessions.index[-1].date().isoformat()
        with closing(self.connect()) as db:
            cached = {
                day: json.loads(payload)
                for day, payload in db.execute(
                    """SELECT day, bars FROM session_cache
                         WHERE symbol=? AND adjustment=? AND day BETWEEN ? AND ? AND fetched>?""",
                    (symbol, adjustment, first, last, time.time() - self.CACHE_SECONDS),
                )
            }
        missing_groups = []
        group = []
        for day, opening, closing_time in sessions.itertuples():
            key = day.date().isoformat()
            if key in cached or opening >= limit:
                if group:
                    missing_groups.append(group)
                    group = []
            else:
                group.append((key, opening, closing_time))
        if group:
            missing_groups.append(group)
        for group in missing_groups:
            for offset in range(0, len(group), 21):
                batch = group[offset:offset + 21]
                data = self.download_minutes(symbol, batch[0][1], min(limit, batch[-1][2]), adjustment)
                by_day = {}
                for bar in data:
                    key = pd.Timestamp(bar["t"]).tz_convert(NY).date().isoformat()
                    by_day.setdefault(key, []).append(bar)
                finalized = []
                for key, opening, closing_time in batch:
                    bars = by_day.get(key, [])
                    cached[key] = bars
                    if closing_time <= limit:
                        finalized.append((symbol, key, adjustment, time.time(), json.dumps(bars)))
                with closing(self.connect()) as db, db:
                    db.executemany("INSERT OR REPLACE INTO session_cache VALUES (?, ?, ?, ?, ?)", finalized)
        return [bar for day in sorted(cached) for bar in cached[day]]

    def download_minutes(self, symbol, start, end, adjustment):
        params = {
            "symbols": symbol, "timeframe": "1Min", "feed": "sip", "adjustment": adjustment,
            "start": start.isoformat(), "end": end.isoformat(), "limit": ALPACA_PAGE_LIMIT,
        }
        headers = {"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret}
        bars = []
        for _ in range(10):
            try:
                response = self.http.get(
                    ALPACA_DATA_URL, params=params, headers=headers, timeout=18, allow_redirects=False,
                )
                if 300 <= response.status_code < 400:
                    raise ResearchError("The Alpaca market-data endpoint returned an unexpected redirect.", 502)
                response.raise_for_status()
                payload = response.json()
            except requests.HTTPError as error:
                status = error.response.status_code
                if status == 429:
                    raise ResearchError("Alpaca rate limit reached. Try again shortly.", 429) from error
                if status in (401, 403):
                    raise ResearchError("Alpaca denied this request. Check the API key and SIP access.", 503) from error
                raise ResearchError(f"Alpaca returned HTTP {status}.", 502) from error
            except (ValueError, requests.RequestException) as error:
                raise ResearchError("Could not retrieve historical bars from Alpaca.", 502) from error
            bars.extend((payload.get("bars") or {}).get(symbol, []))
            token = payload.get("next_page_token")
            if not token:
                return bars
            if token == params.get("page_token"):
                break
            params["page_token"] = token
        raise ResearchError("Alpaca returned an incomplete set of historical bars.", 502)

    @staticmethod
    def aggregate_minutes(minutes, sessions, interval, limit):
        if not minutes:
            return empty_bars()
        frame = pd.DataFrame(minutes)
        frame["t"] = pd.to_datetime(frame["t"], utc=True)
        frame = frame.drop_duplicates("t", keep="last").set_index("t").sort_index()
        records = []
        for _, opening, closing_time, short_window in bar_windows(sessions, interval):
            if closing_time > limit:
                continue
            left, right = frame.index.searchsorted([opening, closing_time])
            if left == right:
                continue
            window = frame.iloc[left:right]
            records.append({
                "timestamp": closing_time, "open": window.o.iloc[0], "high": window.h.max(),
                "low": window.l.min(), "close": window.c.iloc[-1], "volume": window.v.sum(),
                "partial": short_window or len(window) < (closing_time - opening) / pd.Timedelta(1, unit="min"),
            })
        return frame_from_records(records)


def context_start(cutoff, interval, count):
    per_day = max(1, 390 // INTERVALS[interval]) if INTERVALS[interval] else 1
    days = int(np.ceil(count / per_day) * 1.75) + 21
    return cutoff - timedelta(days=days)
