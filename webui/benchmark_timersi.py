"""Run the public monthly ERCOT task with the upstream TimeRSI worker."""

import argparse
import json
import os
import shutil
import sys
from importlib.metadata import version
from pathlib import Path

from .benchmark_fev import fev_task
from .benchmark_tasks import FEV_DATA_REVISION, full_manifest
from .series_model_catalog import TIMESFM_MODEL

TASK_KEY = "ercot_1M"


def preflight():
    missing = []
    if sys.platform != "linux":
        missing.append("Linux with a CUDA-capable NVIDIA GPU")
    if not shutil.which("docker"):
        missing.append("Docker")
    if not (os.environ.get("CLAUDE_CODE_BINARY") or shutil.which("claude")):
        missing.append("Claude Code")
    if not os.environ.get("TIMERSI_VERTEX_PROJECT"):
        missing.append("TIMERSI_VERTEX_PROJECT with Vertex AI access")
    return missing


def run(output):
    import torch
    from huggingface_hub import snapshot_download
    from timersi_u1.fev_adapter import TimeRSIConfig
    from timersi_u1.task_process import fit_predict

    if not torch.cuda.is_available():
        raise RuntimeError("The upstream TimeRSI runner requires CUDA.")
    task = fev_task(full_manifest("fev-bench")["tasks"][TASK_KEY])
    checkpoint = snapshot_download(TIMESFM_MODEL["model_id"], revision=TIMESFM_MODEL["model_revision"])
    forecasts, timing, run_dir = fit_predict(task, TimeRSIConfig(
        checkpoint_path=checkpoint, vertex_project=os.environ["TIMERSI_VERTEX_PROJECT"],
        run_root=str(output.parent / "timersi-runs"),
    ))
    summary = task.evaluation_summary(
        forecasts, model_name="TimeRSI with TimesFM 3.0",
        training_time_s=timing["training_time_s"], inference_time_s=timing["inference_time_s"],
    )
    result = {
        "task": TASK_KEY, "model": summary["model_name"], "source": "Local TimeRSI run",
        "timersi_version": version("timersi-fevbench"), "fev_version": summary["fev_version"],
        "checkpoint": TIMESFM_MODEL["model_id"], "checkpoint_revision": TIMESFM_MODEL["model_revision"],
        "dataset_revision": FEV_DATA_REVISION, "dataset_fingerprint": summary["dataset_fingerprint"],
        "horizon": task.horizon, "rolling_windows": task.num_windows, "forecasts": summary["num_forecasts"],
        "metrics": {metric: summary[metric] for metric in task.metric_names},
        "seconds": timing["total_time_s"], "artifacts": str(run_dir),
    }
    output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if missing := preflight():
        parser.error("TimeRSI runtime is missing " + ", ".join(missing) + ".")
    if args.output.exists():
        parser.error("Choose a new output file.")
    if not args.output.parent.is_dir():
        parser.error("Choose an output directory that exists.")
    run(args.output.resolve())


if __name__ == "__main__":
    main()
