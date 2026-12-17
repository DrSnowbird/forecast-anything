"""Runnable foundation models shared by time series forecasts and benchmarks.

Optional runtimes stay in their providers so every worker can import this catalog.
"""

TIMESFM_KEY = "timesfm-3.0"
TIMESFM_MODEL = {
    "name": "Google TimesFM 3.0",
    "model_id": "google/timesfm-3.0-pytorch",
    "model_revision": "297aa8f81ab7e152fa70c00de64e2da596d50572",
    "context_length": 2048,
    "max_horizon": 120,
    "params": "331M",
    "description": "Close only",
    "provider": "timesfm",
}

CHRONOS_MODELS = {
    "chronos-3-base": {
        "name": "Amazon Chronos-3 Base", "model_id": "amazon/chronos-3-base",
        "model_revision": "82143e8cca0640097599f53020829e66423e1f20",
    },
    "chronos-3-small": {
        "name": "Amazon Chronos-3 Small", "model_id": "amazon/chronos-3-small",
        "model_revision": "807c03969daac1d7048aa2af2b7dadcee11d4747",
    },
}

SERIES_MODELS = {TIMESFM_KEY: TIMESFM_MODEL, **CHRONOS_MODELS}
