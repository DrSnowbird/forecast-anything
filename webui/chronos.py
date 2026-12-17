"""Chronos-3 adapter in a Python environment separate from the WebUI."""

import argparse
import json
import logging
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryFile
from threading import Thread

from .series_model_catalog import CHRONOS_MODELS

LOG = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
BATCH_SIZE = 4



class ChronosProvider:
    batch_size = BATCH_SIZE

    def python(self):
        binary = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        default = ROOT / "env" / "chronos" / binary
        return Path(os.environ.get("FORECAST_ANYTHING_CHRONOS_PYTHON", default)).expanduser().absolute()

    def runtime(self, key):
        requested = os.environ.get("FORECAST_ANYTHING_CHRONOS_DEVICE", "auto").lower()
        if not self.python().is_file():
            return None, "Install Chronos with make setup-chronos."
        if requested not in {"auto", "cuda", "cpu"}:
            return None, "Set FORECAST_ANYTHING_CHRONOS_DEVICE to auto, cuda, or cpu."
        import torch

        if requested != "cpu" and torch.cuda.is_available():
            return "cuda", None
        if requested == "cuda":
            return None, "Chronos was configured for CUDA, but CUDA is unavailable."
        return "cpu", None

    @contextmanager
    def session(self, key, device, check_active):
        from .market_data import ResearchError

        environment = {**os.environ, "PYTHONUNBUFFERED": "1"}
        environment.pop("PYTHONPATH", None)
        with TemporaryFile(mode="w+b") as stderr, subprocess.Popen(
            [str(self.python()), "-m", "webui.chronos", key, device],
            cwd=ROOT, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
            text=True, encoding="utf-8",
        ) as worker:
            responses = Queue()

            def read_output():
                try:
                    for line in worker.stdout:
                        responses.put(line)
                finally:
                    responses.put(None)

            reader = Thread(target=read_output, daemon=True)
            reader.start()

            def response():
                while True:
                    check_active()
                    try:
                        line = responses.get(timeout=.4)
                        break
                    except Empty:
                        continue
                if line is None:
                    raise ResearchError("Chronos could not load or run the checkpoint. See the WebUI log.", 502)
                return line

            def predict(contexts, horizon):
                import numpy as np

                check_active()
                try:
                    worker.stdin.write(json.dumps({"contexts": [context.tolist() for context in contexts],
                                                   "horizon": horizon}, allow_nan=False) + "\n")
                    worker.stdin.flush()
                except BrokenPipeError as error:
                    raise ResearchError("Chronos stopped before returning predictions. See the WebUI log.", 502) from error
                try:
                    forecasts = np.asarray(json.loads(response()), dtype=float)
                except (ValueError, TypeError) as error:
                    raise ResearchError("Chronos returned malformed predictions. See the WebUI log.", 502) from error
                if (forecasts.shape != (len(contexts), horizon, 3) or not np.isfinite(forecasts).all()
                        or (np.diff(forecasts, axis=-1) < 0).any()):
                    raise ResearchError("Chronos returned invalid forecast quantiles.", 502)
                check_active()
                return [(batch[:, 1], batch[:, 0], batch[:, 2]) for batch in forecasts]

            try:
                if response().strip() != "ready":
                    raise ResearchError("Chronos could not initialize its worker. See the WebUI log.", 502)
                yield predict
            finally:
                # Closing stdin lets the worker release its checkpoint. Terminate a cancelled or stalled call.
                try:
                    worker.stdin.close()
                except BrokenPipeError:
                    pass
                try:
                    worker.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    worker.terminate()
                    try:
                        worker.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait()
                reader.join(timeout=1)
                if worker.returncode not in (0, -15, -9):
                    size = stderr.seek(0, os.SEEK_END)
                    stderr.seek(max(0, size - 4096))
                    LOG.error("Chronos worker for %s exited with %s\n%s", key, worker.returncode,
                              stderr.read().decode("utf-8", errors="replace"))


def run_worker(key, device, benchmark=False):
    import sys

    import numpy as np
    import torch
    from chronos import Chronos3Pipeline

    # Cap intra-op parallelism for the small batches used by the dashboard.
    if device == "cpu" and "OMP_NUM_THREADS" not in os.environ:
        torch.set_num_threads(min(4, torch.get_num_threads()))
    spec = CHRONOS_MODELS[key]
    pipeline = None
    if benchmark:
        from importlib.metadata import version

        print(json.dumps({"chronos": version("chronos-forecasting"), "torch": torch.__version__}), flush=True)
    else:
        print("ready", flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        if pipeline is None:
            pipeline = Chronos3Pipeline.from_pretrained(
                spec["model_id"], revision=spec["model_revision"], device_map=device, dtype=torch.float32,
            )
        if benchmark:
            from .benchmark_runner import QUANTILES

            inputs = [{"target": np.asarray(row["target"], dtype=np.float32),
                       "past_covariates": {str(i): np.asarray(values, dtype=np.float32)
                                           for i, values in enumerate(row["covariates"])}}
                      for row in request["inputs"]]
            quantiles, _ = pipeline.predict_quantiles(
                inputs, prediction_length=request["horizon"], quantile_levels=QUANTILES,
                batch_size=BATCH_SIZE, cross_learning=False,
            )
            print(json.dumps([values.numpy().tolist() for values in quantiles], allow_nan=False), flush=True)
            continue
        quantiles, _ = pipeline.predict_quantiles(
            [np.asarray(values, dtype=np.float32) for values in request["contexts"]],
            prediction_length=request["horizon"], quantile_levels=[.1, .5, .9],
            batch_size=BATCH_SIZE, cross_learning=False,
        )
        result = [values.numpy()[0].tolist() for values in quantiles]
        print(json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model", choices=CHRONOS_MODELS)
    parser.add_argument("device", choices=["cpu", "cuda"])
    parser.add_argument("--benchmark", action="store_true")
    arguments = parser.parse_args()
    run_worker(arguments.model, arguments.device, arguments.benchmark)
