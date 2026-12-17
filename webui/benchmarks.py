"""Public benchmark catalog and isolated local jobs."""

import json
import os
import shutil
import signal
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .benchmark_runner import GOOGLE_BENCHMARK_REVISION
from .benchmark_tasks import GIFT_TASKS, LOCAL_METRICS, LOCAL_MODES, LOCAL_TASKS, full_manifest, tasks_for
from .benchmark_ranking import leaderboard_comparison
from .chronos import ChronosProvider
from .series_model_catalog import CHRONOS_MODELS, SERIES_MODELS, TIMESFM_KEY
from .market_data import ResearchError

ROOT = Path(__file__).resolve().parent
SUITES = {
    "gift-eval": {
        "name": "GIFT-Eval", "count": 97, "unit": "configurations", "description": "Salesforce general forecasting evaluation",
        "leaderboard": "https://huggingface.co/spaces/Salesforce/GIFT-Eval",
        "source": f"https://github.com/google-research/timesfm/blob/{GOOGLE_BENCHMARK_REVISION}/timesfm3-usage/benchmarks/gift_eval/all_results.csv",
        "revision": GOOGLE_BENCHMARK_REVISION, "local": True,
        "metrics": {"mase": "MASE", "mwql": "Mean weighted quantile loss", "mae": "MAE", "rmse": "RMSE"},
    },
    "fev-bench": {
        "name": "FEV-Bench", "count": 100, "unit": "tasks", "description": "AutoGluon realistic forecasting tasks",
        "leaderboard": "https://huggingface.co/spaces/autogluon/fev-bench",
        "source": f"https://github.com/google-research/timesfm/blob/{GOOGLE_BENCHMARK_REVISION}/timesfm3-usage/benchmarks/fev_bench/fev_bench_results.csv",
        "revision": GOOGLE_BENCHMARK_REVISION, "local": True,
        "metrics": {"mase": "MASE", "sql": "Scaled quantile loss", "wape": "WAPE", "wql": "Weighted quantile loss"},
    },
    "time": {
        "name": "TIME", "count": 98, "unit": "tasks", "description": "Task-centric evaluation across 50 datasets",
        "leaderboard": "https://huggingface.co/spaces/Real-TSF/TIME-leaderboard",
        "source": "https://huggingface.co/datasets/Real-TSF/TIME-Output/tree/main/results",
        "local": True, "metrics": {"mase": "MASE", "crps": "CRPS"},
    },
}


BENCHMARK_MODELS = SERIES_MODELS


class BenchmarkQuery(BaseModel):
    suite: Literal["gift-eval", "fev-bench", "time"] = "gift-eval"
    mode: Literal["univariate", "multivariate"] = "univariate"
    scope: Literal["selected", "full"] = "selected"
    tasks: list[str] = Field(default_factory=list, max_length=max(map(len, LOCAL_TASKS.values())))
    models: list[str] = Field(default_factory=lambda: [TIMESFM_KEY], min_length=1, max_length=len(BENCHMARK_MODELS))
    resume_from: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def supported_tasks(self):
        if self.scope == "full" and (self.tasks or self.mode != "univariate"):
            raise ValueError("Full-suite runs use every official task in independent-series mode.")
        if self.scope == "selected" and not self.tasks:
            raise ValueError("Choose at least one task for a selected-task run.")
        if len(set(self.tasks)) != len(self.tasks) or not set(self.tasks) <= LOCAL_TASKS[self.suite].keys():
            raise ValueError("Choose distinct tasks from the benchmark catalog.")
        if len(set(self.models)) != len(self.models) or not set(self.models) <= BENCHMARK_MODELS.keys():
            raise ValueError("Choose distinct models from the benchmark catalog.")
        if self.mode not in LOCAL_MODES[self.suite]:
            raise ValueError("Choose a forecast mode supported by this suite.")
        return self


    @property
    def task_keys(self):
        return list(tasks_for(self.suite, self.scope)) if self.scope == "full" else self.tasks


def benchmark_python():
    default = ROOT.parent / "env" / "benchmarks" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return Path(os.environ.get("FORECAST_ANYTHING_BENCHMARK_PYTHON", default)).expanduser().absolute()


def fev_python():
    default = ROOT.parent / "env" / "benchmark-fev" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return Path(os.environ.get("FORECAST_ANYTHING_FEV_PYTHON", default)).expanduser().absolute()


def benchmark_suite_status(suite):
    if not benchmark_python().is_file():
        return "Run make setup-benchmarks to install the benchmark environment."
    if suite != "gift-eval":
        python, package = (fev_python(), "fev") if suite == "fev-bench" else (benchmark_python(), "timebench")
        try:
            installed = python.is_file() and subprocess.run(
                [str(python), "-I", "-c", f"from importlib.metadata import version; version({package!r})"],
                capture_output=True, timeout=3,
            ).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            installed = False
        if not installed:
            return f"Run make setup-benchmarks to install the {SUITES[suite]['name']} evaluator."
    return None


def benchmark_status(model=TIMESFM_KEY):
    if not benchmark_python().is_file():
        return "Run make setup-benchmarks to install the benchmark environment."
    if model in CHRONOS_MODELS:
        return ChronosProvider().runtime(model)[1]
    if os.environ.get("FORECAST_ANYTHING_TIMESFM") != "1":
        return "Start the service with FORECAST_ANYTHING_TIMESFM=1 to enable TimesFM benchmark runs."
    return None


def catalog():
    suites = {}
    for key, spec in SUITES.items():
        snapshot = ROOT / "benchmark_data" / f"{key}.json"
        data = json.loads(snapshot.read_text(encoding="utf-8")) if snapshot.is_file() else {}
        suites[key] = {**spec, **data, "local_tasks": LOCAL_TASKS[key], "local_metrics": LOCAL_METRICS[key],
                       "local_modes": LOCAL_MODES[key], "full_task_count": len(full_manifest(key)["tasks"]), "local_unavailable": benchmark_suite_status(key)}
        leaderboard = ROOT / "benchmark_data" / f"{key}-leaderboard.json"
        if leaderboard.is_file():
            suites[key]["leaderboard_snapshot"] = json.loads(leaderboard.read_text(encoding="utf-8"))
    models = {key: {"name": spec["name"], "revision": spec["model_revision"], "unavailable": benchmark_status(key)}
              for key, spec in BENCHMARK_MODELS.items()}
    return {"suites": suites, "tasks": GIFT_TASKS, "models": models, "model_order": list(models)}


def run_benchmark(jobs, key, query):
    folder = jobs.root / key
    folder.mkdir(parents=True, exist_ok=True)
    old_folder = None
    if query.resume_from:
        previous = jobs.get(query.resume_from)
        request = previous["request"]
        if (previous["kind"] != "series-benchmark" or previous["state"] not in {"cancelled", "failed"}
                or request.get("models", [TIMESFM_KEY]) != query.models
                or request.get("scope", "selected") != query.scope
                or any(request[field] != getattr(query, field) for field in ("mode", "tasks", "suite"))):
            raise ResearchError("Resume a stopped run with its original models, mode, and tasks.")
        old_folder = jobs.root / query.resume_from

    results = []
    total = len(query.task_keys) * len(query.models)
    for model in query.models:
        reason = benchmark_status(model)
        if reason:
            raise ResearchError(reason, 503)
        destination = folder / model
        destination.mkdir()
        if old_folder:
            prior = old_folder / model if (old_folder / model).is_dir() else old_folder
            for filename in ["manifest.json", *(f"{task}.json" for task in query.task_keys)]:
                if (prior / filename).is_file():
                    shutil.copyfile(prior / filename, destination / filename)
        offset = len(results) * len(query.task_keys)
        results.append(run_model(jobs, key, query, model, destination, offset, total))
    if query.scope == "full":
        snapshot = json.loads((ROOT / "benchmark_data" / f"{query.suite}-leaderboard.json").read_text(encoding="utf-8"))
        comparison = leaderboard_comparison(query.suite, results, snapshot, query.models)
        jobs.progress(key, "Full suite complete", total, total, unit="model tasks")
        return {"runs": results, "leaderboard": comparison}
    jobs.progress(key, "Selected tasks complete", total, total, unit="model tasks")
    return results[0] if len(results) == 1 else {"runs": results}


def run_model(jobs, key, query, model, folder, offset, total):
    name = BENCHMARK_MODELS[model]["name"]
    jobs.progress(key, f"Starting {name}", offset, total, unit="model tasks")
    options = ["--model", model, "--suite", query.suite, "--scope", query.scope]
    if query.suite == "fev-bench":
        options.extend(["--fev-python", str(fev_python())])
    if model in CHRONOS_MODELS:
        provider = ChronosProvider()
        options.extend(["--chronos-python", str(provider.python()), "--device", provider.runtime(model)[0]])
    environment = {**os.environ, "PYTHONUNBUFFERED": "1"}
    # Benchmark configuration and output paths are set by the server.
    environment.pop("PYTHONPATH", None)
    with (folder.parent / "benchmark.log").open("a", encoding="utf-8") as log, subprocess.Popen(
        [str(benchmark_python()), "-m", "webui.benchmark_runner", "--directory", str(folder),
         "--mode", query.mode, "--parent", str(os.getpid()), *options, *query.task_keys],
        cwd=ROOT.parent, env=environment, stdout=log, stderr=subprocess.STDOUT, start_new_session=os.name == "posix",
    ) as worker:
        last_update = None
        try:
            while True:
                jobs.check_active(key)
                progress_file = folder / "progress.json"
                if progress_file.is_file():
                    content = progress_file.read_text(encoding="utf-8")
                    if content != last_update:
                        update = json.loads(content)
                        message = update["message"]
                        if update["window_total"]:
                            message += f' · {update["windows"]:,} of {update["window_total"]:,} windows'
                        jobs.progress(key, f"{name} · {message}", offset + update["done"], total, unit="model tasks")
                        last_update = content
                try:
                    code = worker.wait(timeout=.35)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if worker.poll() is None:
                if os.name == "posix":
                    os.killpg(worker.pid, signal.SIGTERM)
                else:
                    worker.terminate()
                try:
                    worker.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    if os.name == "posix":
                        os.killpg(worker.pid, signal.SIGKILL)
                    else:
                        worker.kill()
                    worker.wait()
    if code:
        raise ResearchError("The benchmark worker failed. Open the run log for details.", 502)
    tasks = [json.loads((folder / f"{task}.json").read_text(encoding="utf-8")) for task in query.task_keys]
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    return {"manifest": manifest, "tasks": tasks, "model_name": name}
