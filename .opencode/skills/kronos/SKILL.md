---
name: kronos
description: Kronos Foundation Model for financial markets — web UI setup, model loading, and forecasting via the local Flask app.
version: 1.0.0
license: MIT
---

# Kronos Skill

Kronos is a foundation model for financial candlestick (K-line) sequences. This skill helps you run the Kronos Web UI (Flask app on `http://localhost:7070`), manage its Python environment, and interact with its prediction API.

## Project layout

```
/media/SSD_1TB/git-my/Kronos
├── Makefile              # make setup_env / up / logs / downs
├── requirements.txt      # core deps (numpy, pandas, torch, einops, ...)
├── webui/
│   ├── app.py            # Flask app (port 7070)
│   ├── requirements.txt  # flask, plotly, mcp, openai, ...
│   ├── run.py            # alternative launcher (opens browser)
│   └── start.sh          # startup shell script
├── model/                # Kronos model package (Kronos, KronosTokenizer, KronosPredictor)
├── finetune/             # finetuning pipeline
├── examples/             # prediction example scripts
└── data/                 # (optional) CSV/feather K-line data
```

## Make commands

Run these from the repo root (`/media/SSD_1TB/git-my/Kronos`):

| Command | What it does |
|---------|--------------|
| `make setup_env` | Creates the `.venv`, upgrades pip/build tooling, and installs `webui/requirements.txt` + `requirements.txt`. Runs once. |
| `make up` | Starts `webui/app.py` in the background on `http://localhost:7070`. Logs go to `logs/webui.log`; PID to `logs/webui.pid`. Tells you if it's already running. |
| `make logs` | Tails `logs/webui.log` so you can watch Flask request/output in real time (`Ctrl+C` to exit). |
| `make downs` | Stops the running Web UI using the stored PID (falls back to `pkill -f webui/app.py`). |

Quick start:

```sh
cd /media/SSD_1TB/git-my/Kronos
make setup_env   # one-time
make up          # start web UI at http://localhost:7070
make logs        # watch logs (optional)
make downs       # stop when done
```

Activate the venv manually if needed: `source .venv/bin/activate`

## Web UI API

The Flask app runs on `http://127.0.0.1:7070` and only allows local (`localhost`/`127.0.0.1`) same-origin requests.

### Endpoints

- `GET /` → redirects to `/legacy` (original file-based UI, `templates/index.html`)
- `GET /api/available-models` → list of loadable models + `model_available` flag
- `GET /api/model-status` → whether the Kronos model is available/loaded
- `POST /api/load-model` → load a model. Body: `{ "model_key": "kronos-small", "device": "cpu" }`
- `POST /api/load-data` → load a K-line data file. Body: `{ "file_path": "/path/to/data.csv" }`
- `GET /api/data-files` → list available data files from the `data/` directory
- `POST /api/predict` → run a forecast. Body:
  ```json
  {
    "file_path": "...",
    "lookback": 400,
    "pred_len": 120,
    "temperature": 1.0,
    "top_p": 0.9,
    "sample_count": 1,
    "start_date": "2024-01-01"   // optional custom window
  }
  ```

### Example: load model + predict with curl

```sh
# 1. Start the server
make up

# 2. See available models
curl -s http://localhost:7070/api/available-models

# 3. Load a model (cpu)
curl -s -X POST http://localhost:7070/api/load-model \
  -H "Content-Type: application/json" \
  -d '{"model_key":"kronos-small","device":"cpu"}'

# 4. Run a prediction on a data file
curl -s -X POST http://localhost:7070/api/predict \
  -H "Content-Type: application/json" \
  -d '{"file_path":"./data/XSHG_5min_600977.csv","lookback":400,"pred_len":120}'
```

Prediction results are saved to `webui/prediction_results/prediction_<timestamp>.json`.

## Programmatic usage (Python)

Activate the venv, then:

```python
import sys, os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from model import Kronos, KronosTokenizer, KronosPredictor

tokenizer = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base")
model = Kronos.from_pretrained("NeoQuasar/Kronos-small")
predictor = KronosPredictor(model, tokenizer, max_context=512, device="cpu")

pred_df = predictor.predict(df=x_df, x_timestamp=x_ts, y_timestamp=y_ts,
                            pred_len=120, T=1.0, top_p=0.9, sample_count=1)
```

## Finetuning

The `finetune/` directory contains a Qlib-based pipeline:
1. `finetune/config.py` — set paths (`qlib_data_path`, `dataset_path`, `save_path`, …)
2. `finetune/qlib_data_preprocess.py` — prepare train/val/test pickles
3. `finetune/train_tokenizer.py` — `torchrun --standalone --nproc_per_node=N finetune/train_tokenizer.py`
4. `finetune/train_predictor.py` — same for the predictor
5. `finetune/qlib_test.py --device cuda:0` — backtest

See the README "Finetuning on Your Own Data" section for details.

## Troubleshooting

- **`make setup_env` fails on `metadata-generation-failed` / pandas**: the project's requirement files had a yanked `pandas==2.2.2` and a duplicate `pandas` entry; these were relaxed to `pandas>=2.2.2` and deduplicated. Re-run `make setup_env`.
- **`python3 -m venv` fails with "ensurepip is not available"**: install the venv package, e.g. `sudo apt-get install python3.12-venv`, then re-run.
- **Port 7070 already in use**: another process is holding the port. Stop it or run `make downs` then `make up`.
- **Model not available**: the `model/` package must be importable (run from repo root so `sys.path` resolves it). If missing, the UI falls back to simulated data.

## Notes

- The app is bound to `127.0.0.1` only (localhost). To expose it beyond this machine, change `host="127.0.0.1"` → `host="0.0.0.0"` in `webui/app.py` and adjust the `require_local_browser` middleware, plus open/tunnel port 7070.
- `.venv` and `logs/` are already in `.gitignore` and won't be committed.
