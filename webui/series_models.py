"""Registry for fitted TimesFM output adapters."""

import json
import re
from contextlib import closing
from pathlib import PurePosixPath

from pydantic import BaseModel, StrictBool

from .market_data import ResearchError
from .series_model_catalog import TIMESFM_KEY, TIMESFM_MODEL

BASE_MODEL = {"key": TIMESFM_KEY, "name": TIMESFM_MODEL["name"], "revision": TIMESFM_MODEL["model_revision"]}
DATASET_FIELDS = ("dataset_id", "timestamp_column", "value_column", "cadence", "missing")
TRAINING_FIELDS = ("train_start", "train_end", "validation_end", "test_start", "test_end",
                   "epochs", "batch_size", "learning_rate", "seed", "stride")
MARKET_EXPORT = re.compile(r"_(?:\d+[mhdw])_\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}$", re.IGNORECASE)


class Publication(BaseModel):
    published: StrictBool


def dataset_short_name(filename):
    stem = PurePosixPath(filename.replace("\\", "/")).stem
    return (MARKET_EXPORT.sub("", stem).strip() or "Dataset")[:64]


def series_model_name(short_name, label):
    name = f'{BASE_MODEL["name"]} · {short_name}'
    return f"{name} · {label}" if label else name


class SeriesModelRegistry:
    def __init__(self, market):
        self.market = market
        with closing(market.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS series_models (
                id TEXT PRIMARY KEY, checkpoint TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 1
            )""")
            if "published" not in {column[1] for column in db.execute("PRAGMA table_info(series_models)")}:
                db.execute("ALTER TABLE series_models ADD COLUMN published INTEGER NOT NULL DEFAULT 1")

    @staticmethod
    def register(db, checkpoint):
        db.execute("INSERT INTO series_models (id, checkpoint, published) VALUES (?, ?, 0)",
                   (checkpoint["key"], json.dumps(checkpoint, allow_nan=False)))

    @staticmethod
    def require_published(db, key):
        if key == TIMESFM_KEY:
            return
        row = db.execute("SELECT published FROM series_models WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ResearchError("This time-series model was not found.", 404)
        if not row[0]:
            raise ResearchError("Publish this model in Time Series Fine-tune before using it.", 409)

    def entries(self, key=None, *, published_only=False, include_weights=False):
        with closing(self.market.connect()) as db:
            rows = db.execute("""
                SELECT m.checkpoint, m.published, d.name, e.request, e.result
                FROM series_models AS m
                LEFT JOIN series_datasets AS d ON d.id=json_extract(m.checkpoint, '$.dataset_id')
                LEFT JOIN experiments AS e ON e.id=json_extract(m.checkpoint, '$.revision')
                WHERE (? IS NULL OR m.id=?) AND (NOT ? OR m.published=1)
                ORDER BY m.rowid DESC
            """, (key, key, published_only)).fetchall()
        result = []
        for stored, published, filename, request, run in rows:
            model = json.loads(stored)
            model["published"] = bool(published)
            if "created_at" not in model:
                # Older checkpoints have no reliable completion timestamp.
                settings = json.loads(request) if request else {}
                outcome = json.loads(run) if run else {}
                source = filename or outcome.get("dataset") or "Dataset"
                short_name = dataset_short_name(source)
                model.update(created_at=None, dataset_name=source, dataset_short_name=short_name,
                             name=series_model_name(short_name, model["name"]), base_model=BASE_MODEL,
                             training={field: settings.get(field) for field in TRAINING_FIELDS},
                             windows=outcome.get("windows"), snapshot_sha256=outcome.get("snapshot_sha256"))
            if not include_weights:
                del model["coefficients"]
            result.append(model)
        return result

    def get(self, key, *, include_weights=False):
        entries = self.entries(key, include_weights=include_weights)
        if not entries:
            raise ResearchError("This time-series model was not found.", 404)
        return entries[0]

    def models_for(self, selection):
        entries = self.entries(published_only=True)
        model_fields = ("key", "name", "revision", "horizon", "runtime")
        return [dict(BASE_MODEL), *({field: model[field] for field in model_fields} for model in entries
                              if all(model[field] == selection[field] for field in DATASET_FIELDS))]

    def publish(self, key, published):
        with closing(self.market.connect()) as db, db:
            updated = db.execute("UPDATE series_models SET published=? WHERE id=?", (published, key))
            if not updated.rowcount:
                raise ResearchError("This time-series model was not found.", 404)
        return self.get(key)

    def delete(self, key):
        with closing(self.market.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("""
                SELECT 1 FROM experiments AS e
                WHERE e.state IN ('queued', 'running') AND (
                    (e.kind='series' AND json_type(e.request,'$.model_keys') IS NOT 'array'
                     AND json_extract(e.request,'$.model_key')=?)
                    OR (e.kind IN ('series', 'series-backtest') AND EXISTS (
                        SELECT 1 FROM json_each(e.request,'$.model_keys') WHERE value=?
                    ))
                ) LIMIT 1
            """, (key, key)).fetchone()
            if active:
                raise ResearchError("Wait for active forecasts and backtests using this model to finish before deleting it.", 409)
            if not db.execute("DELETE FROM series_models WHERE id=?", (key,)).rowcount:
                raise ResearchError("This time-series model was not found.", 404)
        return {"deleted": key}
