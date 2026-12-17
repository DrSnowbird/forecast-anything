"""Google TimesFM 3.0 inference for both forecasting workspaces."""

import importlib.util
import os

import numpy as np

from .market_data import ResearchError
from .series_model_catalog import TIMESFM_KEY, TIMESFM_MODEL

TIMESFM_BATCH_SIZE = 4



class TimesFMForecaster:
    def __init__(self):
        self.backend = os.environ.get("FORECAST_ANYTHING_TIMESFM_BACKEND", "torch")
        self.predictor = None

    def status(self):
        if os.environ.get("FORECAST_ANYTHING_TIMESFM") != "1":
            return "Enable TimesFM for local research with FORECAST_ANYTHING_TIMESFM=1."
        if self.backend not in {"torch", "mlx"}:
            return "Set FORECAST_ANYTHING_TIMESFM_BACKEND to torch or mlx."
        package = "mlx" if self.backend == "mlx" else "torch"
        if not importlib.util.find_spec("timesfm3") or not importlib.util.find_spec(package):
            return f"Install the optional TimesFM dependencies for {self.backend} first."
        return None

    def load(self):
        reason = self.status()
        if reason:
            raise ResearchError(reason, 503)
        if self.predictor is None:
            if self.backend == "mlx":
                from timesfm3.mlx import TimesFM3Forecaster

                options = {}
            else:
                import torch
                from timesfm3.torch import TimesFM3Forecaster

                options = {"device": "cuda" if torch.cuda.is_available() else "cpu", "per_core_batch_size": TIMESFM_BATCH_SIZE}
            self.predictor = TimesFM3Forecaster.from_pretrained(
                TIMESFM_MODEL["model_id"], revision=TIMESFM_MODEL["model_revision"], **options,
            )
    @staticmethod
    def context(values):
        series = np.asarray(values, dtype=np.float32)
        if series.ndim != 1 or series.size == 0 or not np.isfinite(series).all():
            raise ResearchError("TimesFM needs one finite numeric series.")
        return series

    @staticmethod
    def quantiles(output, horizon):
        median = np.asarray(output.forecast, dtype=float)
        quantiles = np.asarray(output.quantiles, dtype=float)
        if (median.shape != (horizon,) or quantiles.shape != (horizon, 9)
                or not np.isfinite(median).all() or not np.isfinite(quantiles).all()):
            raise ResearchError("TimesFM returned an invalid forecast.", 502)
        return median, quantiles[:, 0], quantiles[:, -1]

    def __call__(self, values, horizon):
        self.load()
        output = self.predictor.predict(self.context(values), horizon=horizon, return_quantiles=True, sort_quantiles=True)
        return self.quantiles(output, horizon)

    def predict_windows(self, contexts, horizon):
        self.load()
        outputs = self.predictor.predict_batch([self.context(values) for values in contexts], horizon=horizon,
                                               return_quantiles=True, sort_quantiles=True)
        return [self.quantiles(output, horizon) for output in outputs]
