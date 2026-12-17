"""Selected public forecasting benchmark tasks, run in the optional benchmark environment."""

import argparse
import json
import math
import os
import time
import subprocess
from contextlib import ExitStack
from importlib.metadata import version
from pathlib import Path

from .benchmark_tasks import (
    FEV_DATA_REVISION, FEV_DATASET, FEV_EVALUATOR, LOCAL_MODES, LOCAL_TASKS,
    QUANTILES, TIME_DATA_REVISION, TIME_DATASET, TIME_EVALUATOR, full_manifest, tasks_for,
)
from .series_model_catalog import SERIES_MODELS, TIMESFM_KEY

GIFT_DATASET = "Salesforce/GiftEval"
GIFT_REVISION = "30841734ac5cfddbd0c3bad6d09d2b6b32becbb0"
GIFT_EVALUATOR = "de4e3e661b536b47ccb94090b72e76bb5c937b43"
GOOGLE_BENCHMARK_REVISION = "918df02c9d366b2145bc5876135fa2131d3ed2a6"

DATA = {
    "gift-eval": ("GIFT-Eval", GIFT_DATASET, GIFT_REVISION, "gift_evaluator_revision", GIFT_EVALUATOR),
    "fev-bench": ("FEV-Bench", FEV_DATASET, FEV_DATA_REVISION, "fev_evaluator_revision", FEV_EVALUATOR),
    "time": ("TIME", TIME_DATASET, TIME_DATA_REVISION, "time_evaluator_revision", TIME_EVALUATOR),
}


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
    temp.replace(path)


def run(directory, tasks, mode, parent, model_key, chronos_python, device, suite="gift-eval", fev_python=None, scope="selected"):
    with ExitStack() as stack:
        evaluate(directory, tasks, mode, parent, model_key, chronos_python, device, stack, suite, fev_python, scope)


def evaluate(directory, tasks, mode, parent, model_key, chronos_python, device, stack, suite, fev_python, scope):
    import numpy as np
    import torch

    specs = tasks_for(suite, scope)
    task_total = len(tasks)
    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    batch_size = 4

    def report(message, done, windows=None, window_total=None):
        if os.getppid() != parent:
            raise SystemExit("The benchmark server exited.")
        write_json(directory / "progress.json", {
            "message": message, "done": done, "total": task_total, "windows": windows, "window_total": window_total,
        })

    timesfm = model_key == TIMESFM_KEY
    model = SERIES_MODELS[model_key]
    model_id, revision = model["model_id"], model["model_revision"]
    report(f"Loading {model_id}", 0)
    if timesfm:
        from timesfm3.torch import TimesFM3Evaluator

        predictor = TimesFM3Evaluator.from_pretrained(model_id, revision=revision, device=device,
                                                      per_core_batch_size=batch_size)
        versions = {"timesfm": version("timesfm"), "torch": version("torch"),
                    "google_protocol_revision": GOOGLE_BENCHMARK_REVISION,
                    "symmetric_averaging": True, "sort_quantiles": True, "make_positive": True}

        def predict(batch, horizon):
            return [output.quantiles for output in predictor.predict_batch(
                [entry["target"] for entry in batch], horizon=horizon,
                past_only_covariates=[entry.get("past_feat_dynamic_real") for entry in batch],
                univariate=mode == "univariate",
            )]
    else:
        worker = stack.enter_context(subprocess.Popen(
            [chronos_python, "-m", "webui.chronos", model_key, device, "--benchmark"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        ))
        stack.callback(worker.stdin.close)
        versions = read_worker(worker, "Chronos")

        def predict(batch, horizon):
            inputs = []
            for entry in batch:
                target = np.atleast_2d(entry["target"])
                covariates = entry.get("past_feat_dynamic_real")
                if mode == "univariate":
                    inputs.extend({"target": finite_list(row), "covariates": []} for row in target)
                else:
                    inputs.append({"target": finite_list(target),
                                   "covariates": finite_list(np.atleast_2d(covariates)) if covariates is not None else []})
            worker.stdin.write(json.dumps({"inputs": inputs, "horizon": horizon}, allow_nan=False) + "\n")
            worker.stdin.flush()
            output = iter(read_worker(worker, "Chronos"))
            distributions = []
            for entry in batch:
                target = entry["target"]
                if mode == "univariate":
                    quantiles = np.concatenate([next(output) for _ in np.atleast_2d(target)], axis=0)
                else:
                    quantiles = np.asarray(next(output))
                distributions.append(quantiles[0] if target.ndim == 1 else quantiles)
            return distributions

        def finite_list(values):
            return np.where(np.isfinite(values), values, None).tolist()

    suite_name, dataset_id, dataset_revision, evaluator_field, evaluator_revision = DATA[suite]
    if suite == "fev-bench":
        fev = stack.enter_context(subprocess.Popen(
            [fev_python, "-m", "webui.benchmark_fev"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        ))
        stack.callback(fev.stdin.close)
        versions.update(read_worker(fev, "FEV"))
    elif suite == "time":
        versions["timebench"] = version("timebench")

    provenance = {
        "suite": suite_name, "scope": "Selected tasks", "mode": mode, "tasks": tasks, "model": model_id,
        "model_revision": revision, "dataset": dataset_id, "dataset_revision": dataset_revision,
        evaluator_field: evaluator_revision,
        "gluonts": version("gluonts"), "datasets": version("datasets"), **versions,
        "device": device, "machine": os.uname().machine if hasattr(os, "uname") else os.environ.get("PROCESSOR_ARCHITECTURE"),
    }
    if scope == "full":
        provenance.update(scope="Full suite", leaderboard_revision=full_manifest(suite)["reference"]["revision"],
                          inputs="Historical target only; independent variates")
    manifest_path = directory / "manifest.json"
    if manifest_path.is_file() and json.loads(manifest_path.read_text(encoding="utf-8")) != provenance:
        raise ValueError("Benchmark dependencies, data, or runtime changed. Start a fresh run.")
    write_json(manifest_path, provenance)

    for index, key in enumerate(tasks):
        task = specs[key]
        if (directory / f"{key}.json").exists():
            report(f"Restored {task['name']}", index + 1)
            continue
        started = time.monotonic()
        report(f"Preparing data for {task['name']}", index)

        def task_progress(seen, total):
            report(f"Scoring {task['name']}", index, seen, total)

        if suite == "fev-bench":
            result = evaluate_fev(fev, task, predict, batch_size, task_progress)
        elif suite == "time":
            result = evaluate_time(task, predict, batch_size, task_progress)
        else:
            result = evaluate_gift(task, predict, batch_size, task_progress)
        write_json(directory / f"{key}.json", {
            **{field: task[field] for field in ("dataset", "name", "frequency") if field in task},
            **result, "key": key, "seconds": round(time.monotonic() - started, 3),
        })
        report(f"Completed {task['name']}", index + 1)


def evaluate_gift(task, predict, batch_size, progress):
    import numpy as np
    from gift_eval.data import Dataset
    from gluonts.ev.metrics import MAE, MASE, MeanWeightedSumQuantileLoss, RMSE
    from gluonts.itertools import batcher
    from gluonts.model import evaluate_model
    from gluonts.model.forecast import QuantileForecast
    from gluonts.time_feature import get_seasonality
    from huggingface_hub import snapshot_download

    os.environ["FORECAST_ANYTHING_GIFT_DATA"] = snapshot_download(
        GIFT_DATASET, repo_type="dataset", revision=GIFT_REVISION,
        allow_patterns=[task["dataset"] + "/*"], token=False,
    )
    dataset = Dataset(name=task["dataset"], term=task.get("term", "short"), to_univariate=False,
                      storage_env_var="FORECAST_ANYTHING_GIFT_DATA")
    horizon = dataset.prediction_length
    window_total = len(dataset.test_data)
    seen = 0
    example = {}

    class GluonPredictor:
        def predict(self, inputs):
            nonlocal seen
            for batch in batcher(inputs, batch_size):
                for entry, output in zip(batch, predict(batch, horizon), strict=True):
                    context = entry["target"]
                    start = entry["start"] + context.shape[-1]
                    quantiles = output.transpose(2, 1, 0) if output.ndim == 3 else output.T
                    if not example:
                        example.update(plot_example(entry, output, next(iter(dataset.test_data.label)), horizon))
                    yield QuantileForecast(quantiles, start, [str(q) for q in QUANTILES])
                seen += len(batch)
                progress(seen, window_total)

    metrics = evaluate_model(
        GluonPredictor(), test_data=dataset.test_data,
        metrics=[MAE(), MASE(), RMSE(), MeanWeightedSumQuantileLoss(quantile_levels=QUANTILES)],
        seasonality=get_seasonality(dataset.freq), batch_size=batch_size, axis=None,
        mask_invalid_label=True, allow_nan_forecast=False,
    ).iloc[0]
    return {"horizon": horizon, "windows": window_total, "variates": dataset.target_dim,
            "example": example, "metrics": finite_metrics(metrics)}


def finite_metrics(metrics):
    return {name: float(value) if math.isfinite(value) else None for name, value in metrics.items()}


def plot_example(entry, output, label, horizon):
    import numpy as np
    import pandas as pd

    context = entry["target"]
    start = entry["start"] + context.shape[-1]
    history = np.atleast_2d(context)[0][-64:]
    actual = np.atleast_2d(label["target"])[0]
    forecast = output[0] if output.ndim == 3 else output
    periods = pd.period_range(start - len(history), periods=len(history) + horizon, freq=start.freq)
    return {
        "timestamps": periods.to_timestamp().strftime("%Y-%m-%dT%H:%M:%S").tolist(),
        "history": np.where(np.isfinite(history), history, None).tolist(),
        "actual": np.where(np.isfinite(actual), actual, None).tolist(),
        "median": forecast[:, 4].tolist(), "p10": forecast[:, 0].tolist(), "p90": forecast[:, -1].tolist(),
    }


def read_worker(worker, name):
    line = worker.stdout.readline()
    if not line:
        raise RuntimeError(f"The {name} worker closed before sending its result.")
    return json.loads(line)


def evaluate_fev(worker, task, predict, batch_size, progress):
    import numpy as np

    def send(value):
        worker.stdin.write(json.dumps(value, allow_nan=False) + "\n")
        worker.stdin.flush()

    send({"task": task, "batch_size": batch_size})
    while True:
        response = read_worker(worker, "FEV")
        if "contexts" in response:
            inputs = [{"target": np.asarray(values, dtype=np.float32)} for values in response["contexts"]]
            send([output.T.tolist() for output in predict(inputs, task["horizon"])])
        elif "progress" in response:
            progress(*response["progress"])
        else:
            return response


def evaluate_time(task, predict, batch_size, progress):
    import numpy as np
    from gluonts.itertools import batcher
    from gluonts.time_feature import get_seasonality
    from huggingface_hub import snapshot_download
    from timebench.evaluation.data import Dataset, get_dataset_settings, load_dataset_config
    from timebench.evaluation.metrics import compute_per_window_metrics_from_quantiles

    name, term = task["dataset"], task["term"]
    storage = snapshot_download(TIME_DATASET, repo_type="dataset", revision=TIME_DATA_REVISION,
                                allow_patterns=[name + "/*"], token=False)
    settings = get_dataset_settings(name, term, load_dataset_config())
    dataset = Dataset(name=name, term=term, storage_path=storage, **settings)
    horizon = dataset.prediction_length
    test = dataset.test_data
    total = len(test)
    seasonality = get_seasonality(dataset.freq)
    example = {}
    scores = {metric: [] for metric in ("MASE", "CRPS", "MAE", "RMSE")}
    seen = 0
    for batch in batcher(zip(test.input, test.label, strict=True), batch_size):
        contexts, labels = zip(*batch)
        for entry, output, label in zip(contexts, predict(contexts, horizon), labels, strict=True):
            forecast = output[None, ...] if output.ndim == 2 else output
            metrics = compute_per_window_metrics_from_quantiles(
                forecast.transpose(2, 0, 1)[None, None, ...],
                np.atleast_2d(label["target"])[None, None, ...],
                np.atleast_2d(entry["target"])[None, None, ...],
                seasonality=seasonality, quantile_levels=QUANTILES,
            )
            for metric in scores:
                scores[metric].extend(metrics[metric].ravel())
            if not example:
                example = plot_example(entry, output, label, horizon)
        seen += len(batch)
        progress(seen, total)
    averages = {}
    for metric, values in scores.items():
        values = np.asarray(values)
        valid = values[np.isfinite(values)]
        averages[metric] = float(valid.mean()) if valid.size else None
    return {"horizon": horizon, "windows": total, "variates": dataset.target_dim,
            "example": example, "metrics": averages}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--mode", choices=["univariate", "multivariate"], required=True)
    parser.add_argument("--parent", type=int, required=True)
    parser.add_argument("tasks", nargs="+")
    parser.add_argument("--suite", choices=list(LOCAL_TASKS), default="gift-eval")
    parser.add_argument("--scope", choices=["selected", "full"], default="selected")
    parser.add_argument("--fev-python")
    parser.add_argument("--model", choices=SERIES_MODELS, default=TIMESFM_KEY)
    parser.add_argument("--chronos-python")
    parser.add_argument("--device", choices=["cpu", "cuda"])
    args = parser.parse_args()
    if args.model == TIMESFM_KEY and os.environ.get("FORECAST_ANYTHING_TIMESFM") != "1":
        parser.error("Enable TimesFM for local research with FORECAST_ANYTHING_TIMESFM=1.")
    if set(args.tasks) - tasks_for(args.suite, args.scope).keys() or args.mode not in LOCAL_MODES[args.suite]:
        parser.error("Choose tasks and a mode supported by the selected suite.")
    if args.suite == "fev-bench" and not args.fev_python:
        parser.error("Set up the FEV-Bench evaluator first.")
    run(args.directory, args.tasks, args.mode, args.parent, args.model, args.chronos_python, args.device, args.suite, args.fev_python, args.scope)


if __name__ == "__main__":
    main()
