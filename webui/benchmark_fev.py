"""Prepare and score forecast batches with the pinned FEV evaluator."""

import json
import sys
from importlib.metadata import version

from .benchmark_tasks import FEV_DATA_REVISION, FEV_DATASET, QUANTILES


def fev_task(spec):
    import fev
    from huggingface_hub import hf_hub_download

    definition = spec.get("definition")
    if definition:
        (filename,) = spec["data_files"]
        options = {**definition, "dataset_config": None, "task_name": spec["name"]}
    else:
        filename = f"{spec['data_path']}/train-00000-of-00001.parquet"
        options = {
            "horizon": spec["horizon"], "num_windows": spec["num_windows"], "seasonality": spec["seasonality"],
            "eval_metric": "SQL", "quantile_levels": QUANTILES, "static_columns": [],
            "extra_metrics": ["MASE", {"name": "WAPE", "epsilon": 1.0}, {"name": "WQL", "epsilon": 1.0}],
        }
    options["dataset_path"] = hf_hub_download(
        FEV_DATASET, filename, repo_type="dataset", revision=FEV_DATA_REVISION, token=False,
    )
    return fev.Task(**options)


def evaluate(spec, batch_size, read, send):
    import datasets
    import numpy as np
    import pandas as pd

    task = fev_task(spec)
    example = None
    total = 0
    scores = {name: [] for name in task.metric_names}
    for index, window in enumerate(task.iter_windows(num_proc=1), start=1):
        past, _ = window.get_input_data()
        parts = {}
        for target in window.target_columns:
            forecasts = []
            for offset in range(0, len(past), batch_size):
                rows = past[offset:offset + batch_size]
                # Bound transfers to the largest supported model context.
                contexts = [finite_values(values[-32768:]) for values in rows[target]]
                send({"contexts": contexts})
                output = read()
                if len(output) != len(contexts):
                    raise ValueError("The forecast batch size did not match the FEV inputs.")
                forecasts.append(datasets.Dataset.from_list([
                    {"predictions": forecast[4], **{str(q): values for q, values in zip(QUANTILES, forecast, strict=True)}}
                    for forecast in output
                ]))
                if example is None:
                    future = window.get_ground_truth()[0]
                    timestamps = list(rows[window.timestamp_column][0][-64:]) + list(future[window.timestamp_column])
                    example = {
                        "timestamps": pd.DatetimeIndex(timestamps).strftime("%Y-%m-%dT%H:%M:%S").tolist(),
                        "history": contexts[0][-64:], "actual": finite_values(future[target]),
                        "median": output[0][4], "p10": output[0][0], "p90": output[0][-1],
                    }
            parts[target] = datasets.concatenate_datasets(forecasts)
        predictions = task.clean_and_validate_predictions(datasets.DatasetDict(parts))
        metrics = window.compute_metrics(predictions, metrics=task.metrics, seasonality=task.seasonality,
                                         quantile_levels=task.quantile_levels)
        for name in scores:
            scores[name].append(metrics[name])
        total += len(past) * len(window.target_columns)
        send({"progress": [index, task.num_windows]})
    means = {name: float(np.mean(values)) for name, values in scores.items()}
    send({"metrics": {name: value if np.isfinite(value) else None for name, value in means.items()},
          "example": example, "windows": total, "variates": len(task.target_columns), "horizon": task.horizon})


def finite_values(values):
    import numpy as np

    data = np.asarray(values, dtype=np.float32)
    return np.where(np.isfinite(data), data, None).tolist()


def main():
    # Keep the data protocol separate from library diagnostics.
    output, sys.stdout = sys.stdout, sys.stderr

    def read():
        return json.loads(sys.stdin.readline())

    def send(message):
        print(json.dumps(message, allow_nan=False), file=output, flush=True)

    send({"fev": version("fev"), "fev_datasets": version("datasets"),
          "fev_numpy": version("numpy"), "fev_scipy": version("scipy")})
    for line in sys.stdin:
        params = json.loads(line)
        evaluate(params["task"], params["batch_size"], read, send)


if __name__ == "__main__":
    main()
