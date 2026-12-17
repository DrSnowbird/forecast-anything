"""Pinned datasets and task selections for local public benchmarks."""

import json
from functools import lru_cache
from pathlib import Path


GIFT_TASKS = {
    "saugeen-daily": {"dataset": "saugeenday/D", "name": "Saugeen river flow", "frequency": "Daily", "horizon": 30},
    "births-monthly": {"dataset": "us_births/M", "name": "US births", "frequency": "Monthly", "horizon": 12},
    "ett-daily": {"dataset": "ett1/D", "name": "Electricity transformer temperature", "frequency": "Daily", "horizon": 30},
}

FEV_DATASET = "autogluon/fev_datasets"
FEV_DATA_REVISION = "d3e7e720f4158eab03ebcb021f1cce779cd92acc"
FEV_EVALUATOR = "34611b2eca06541dd823888093f68e354ef1ced1"
# Official task parameters with no dynamic or static covariates.
FEV_TASKS = {
    "solar-weekly": {"dataset": "solar_1W", "data_path": "solar/1W", "name": "Solar power", "frequency": "Weekly", "horizon": 13,
                     "num_windows": 1, "seasonality": 1},
    "ercot-monthly": {"dataset": "ercot_1M", "data_path": "ercot/1M", "name": "ERCOT electricity demand", "frequency": "Monthly", "horizon": 12,
                      "num_windows": 15, "seasonality": 12},
}

TIME_DATASET = "Real-TSF/TIME"
TIME_DATA_REVISION = "83e3d0b3be28d11c7182bffcc1892d19b36c4da1"
TIME_EVALUATOR = "3192c8ef45003ae7e86298cc1fce51e797ac743b"
TIME_TASKS = {
    "auto-production-monthly": {"dataset": "Auto_Production_SF/M", "term": "short", "name": "Auto production",
                                "frequency": "Monthly", "horizon": 12},
    "commodity-production-monthly": {"dataset": "Commodity_Production/M", "term": "short",
                                     "name": "Commodity production", "frequency": "Monthly", "horizon": 12},
}

LOCAL_TASKS = {"gift-eval": GIFT_TASKS, "fev-bench": FEV_TASKS, "time": TIME_TASKS}
LOCAL_METRICS = {
    "gift-eval": {"MASE[0.5]": "MASE", "mean_weighted_sum_quantile_loss": "Mean weighted quantile loss",
                  "MAE[0.5]": "MAE", "RMSE[mean]": "RMSE"},
    "fev-bench": {"SQL": "Scaled quantile loss", "MASE": "MASE", "WAPE": "WAPE", "WQL": "Weighted quantile loss"},
    "time": {"MASE": "MASE", "CRPS": "CRPS", "MAE": "MAE", "RMSE": "RMSE"},
}
LOCAL_MODES = {
    "gift-eval": ["univariate", "multivariate"],
    "fev-bench": ["univariate"],
    "time": ["univariate"],
}

QUANTILES = [i / 10 for i in range(1, 10)]


@lru_cache(maxsize=3)
def full_manifest(suite):
    path = Path(__file__).with_name("benchmark_data") / f"{suite}-full.json"
    return json.loads(path.read_text(encoding="utf-8"))


def tasks_for(suite, scope):
    return full_manifest(suite)["tasks"] if scope == "full" else LOCAL_TASKS[suite]
