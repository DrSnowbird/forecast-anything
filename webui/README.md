# Forecast Anything

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands from the repository root.

```sh
make setup-env
make up
```

`make setup-env` creates the Python 3.12 environment in `.venv` and installs both sets of requirements. You can rerun it after updating the checkout. To use a different environment directory, pass the same `VENV` value to both commands.

Open [Forecast Anything](http://127.0.0.1:7070). The original file-based interface is at [Legacy UI](http://127.0.0.1:7070/legacy).

Use `make help` to list commands, `make logs` to follow the server log, and `make down` to stop the managed server. Press Ctrl+C to leave the log view. The server log is saved at `.webui-run/webui.log`. Set a different port with `make up PORT=7071`. Set `VENV` to use a different environment directory.

Run `make download-models` to prefetch Kronos-mini, Kronos-small, Kronos-base, both Kronos tokenizers, Google TimesFM 3.0, and Amazon Chronos-3 Base and Small. It caches the revisions used by Forecast and Backtest as well as the Kronos default revisions used by the legacy UI and examples. The command uses the Hugging Face cache shared with the app. Rerunning it reuses cached files, and `HF_HOME` can point both the command and the app to another cache location. Optional runtimes still use their setup commands, and fine-tuned checkpoints are created locally by training.

## Table of contents

- [Google TimesFM and general time series](#google-timesfm-and-general-time-series)
- [Amazon Chronos for Time Series Forecast and Backtest](#amazon-chronos-for-time-series-forecast-and-backtest)
- [Public forecasting benchmarks](#public-forecasting-benchmarks)
  - [TimeRSI FEV-Bench pilot](#timersi-fev-bench-pilot)
- [Market data and forecasts](#market-data-and-forecasts)
  - [Model comparisons and experiments](#model-comparisons-and-experiments)
- [REST API](#rest-api)
- [MCP clients](#mcp-clients)
- [Original file-based UI](#original-file-based-ui)
- [✨ Features](#-features)
- [🚀 Quick Start](#-quick-start)
  - [Method 1: Start with Python script](#method-1-start-with-python-script)
  - [Method 2: Start with Shell script](#method-2-start-with-shell-script)
  - [Method 3: Start Flask application directly](#method-3-start-flask-application-directly)
- [📋 Usage Steps](#-usage-steps)
- [🔧 Prediction Quality Parameters](#-prediction-quality-parameters)
  - [Temperature (T)](#temperature-t)
  - [Nucleus Sampling (top_p)](#nucleus-sampling-top_p)
  - [Sample Count](#sample-count)
- [📊 Supported Data Formats](#-supported-data-formats)
  - [Required Columns](#required-columns)
  - [Optional Columns](#optional-columns)
- [🤖 Model Support](#-model-support)
- [🖥️ GPU Acceleration Support](#-gpu-acceleration-support)
- [⚠️ Notes](#-notes)
- [🔍 Comparison Analysis](#-comparison-analysis)
- [🛠️ Technical Architecture](#-technical-architecture)
- [📝 Troubleshooting](#-troubleshooting)
  - [Common Issues](#common-issues)
  - [Log Viewing](#log-viewing)
- [📄 License](#-license)
- [🤝 Contributing](#-contributing)
- [📞 Support](#-support)

## Google TimesFM and general time series

The optional Google TimesFM 3.0 checkpoint is for local, non-commercial research under its [checkpoint license](https://huggingface.co/google/timesfm-3.0-pytorch/blob/main/LICENSE). Install the runtime and start the service with TimesFM enabled.

```sh
make setup-timesfm
FORECAST_ANYTHING_TIMESFM=1 make up
```

If the WebUI is already running, use `make down` first so the new process receives the setting. TimesFM downloads the pinned checkpoint (about 1.32 GB) on first use if it is missing from the Hugging Face cache. Apple Silicon defaults to PyTorch on CPU, and machines with CUDA use PyTorch on CUDA. To try Google's MLX backend on Apple Silicon, install `uv pip install --python .venv/bin/python 'timesfm[mlx]==3.0.2'` and also set `FORECAST_ANYTHING_TIMESFM_BACKEND=mlx` when starting. The two backends can produce slightly different values, and saved runs record the backend used. [Google Research TimesFM](https://github.com/google-research/timesfm)

- **Stock Forecast / Backtest:** Select **Google TimesFM 3.0** alongside Kronos models. TimesFM uses closing prices and shares the cutoff, lookback, and exchange timestamps with the other models. Backtests include prediction-band coverage when observed closes are present.
- **Time Series Forecast:** Upload a UTF-8 CSV with a timestamp column and a numeric target. Choose the columns and confirm the cadence. Naive timestamps are interpreted as UTC. Use **Historical replay** to compare the median and P10–P90 band with observations after the cutoff. Open **Compare models** to overlay up to six compatible models on the same history and cutoff. Replay reports accuracy for each model, and the predictions CSV identifies each model and revision. Forward filling, if selected, uses preceding values only.
- **Time Series Backtest:** Choose a test period and the stride between forecast origins. Compare up to six models on identical rolling windows. The results include MAE, RMSE, bias, P10–P90 coverage and mean width, plus last-value and optional seasonal baselines. The seasonal comparison reports the sample size and model error on the same rows as the baseline. Use the lead selector to inspect forecasts and download the predictions CSV or JSON report.
- **Time Series Fine-tune:** Choose the training and validation dates and review the usable window counts. The job trains a small output adapter using P10/P50/P90 pinball loss with a frozen TimesFM 3.0 backbone, then saves the checkpoint with the lowest validation loss. Select **Run a held-out backtest** to compare the new checkpoint with the pretrained model on a later split. After you publish the checkpoint from the registry, it appears in Time Series Forecast and Backtest for the same dataset, target, cadence, and missing-value policy. Use the same backend and a horizon within the trained range.
- Fine-tuning first loads the TimesFM checkpoint, then generates the training and validation predictions. Progress shows the window counts during this stage and the epoch count while fitting the adapter. Increase **Stride** for a faster trial with fewer windows. **Use suggested dates** restores the default splits if an edited split fails validation.
- Each rolling backtest accepts up to 256 windows. For a longer period, increase the stride. Training and validation each use up to 256 evenly spaced usable windows. Only observed targets contribute to evaluation. The Time Series tabs keep the dataset and column mapping in the current browser tab.

## Amazon Chronos for Time Series Forecast and Backtest

```sh
make setup-chronos
make up
```

Chronos-3 Base and Small appear in **Time Series Data → Forecast** and **Backtest**. Forecast supports either model on its own or alongside TimesFM and published adapters. Backtest can evaluate one or more models on the same rolling windows. The models use the selected numeric target and the app’s shared calendar, and the run records the checkpoint revision and runtime.

Chronos uses its own environment in `env/chronos`. Set `FORECAST_ANYTHING_CHRONOS_PYTHON` if you use a different Python executable. Chronos downloads any missing weights into the Hugging Face cache on first use. The worker uses CUDA when available and CPU otherwise, including on Apple Silicon. Set `FORECAST_ANYTHING_CHRONOS_DEVICE=cpu` or `cuda` to choose explicitly. Use Small for faster CPU runs. Chronos runs independently of the TimesFM research opt-in.

## Public forecasting benchmarks

Open **Time Series Data → Benchmarks** to browse Google’s published TimesFM 3.0 scores for GIFT-Eval, FEV-Bench, and TIME. Each snapshot links to its pinned source and the official leaderboard. TIME results show the published model’s per-task mean MASE and CRPS computed over its valid window and variate scores. The suite's leaderboard provides the normalized aggregate scores.

Under **Local runs**, choose one or more of Google TimesFM 3.0, Chronos-3 Base, and Chronos-3 Small. Each model sees the same evaluation windows for each selected task. The table shows the scores, the chart overlays forecasts and observed values for an example window, and the CSV includes model and dataset revisions.

| Suite | Local tasks | Scores |
| --- | --- | --- |
| GIFT-Eval | Saugeen river flow, US births, daily ETT1 | MASE, mean weighted quantile loss, MAE, RMSE |
| FEV-Bench | Weekly solar power and monthly ERCOT demand | SQL, MASE, WAPE, WQL |
| TIME | Monthly auto and commodity production, short horizon | MASE, CRPS, MAE, RMSE |

Choose **Full suite** under **Run scope** to evaluate all 97 GIFT-Eval configurations, 100 FEV-Bench tasks, or 98 TIME tasks. All selected models get the same official test windows and forecast historical targets independently. The full run uses pinned datasets and can take hours or longer. Cancel and resume a run to reuse completed tasks with matching versions.

The full-suite comparison shows normalized MASE and CRPS for GIFT-Eval and TIME, and SQL skill score and win rate for FEV-Bench. These use the official Seasonal Naive references and, for FEV win rate, the published SQL peer scores. Positions are estimates against the pinned public snapshots. Local settings and data overlap can differ from published submissions. A position requires a valid local score for every configuration. The published leaderboard remains available on each suite tab.

**Selected tasks** mode scores all test windows for the smaller sets listed above.

```sh
make setup-benchmarks
make setup-chronos
FORECAST_ANYTHING_TIMESFM=1 make up
```

Use `make down` before relaunching an active service. The benchmark runtime is installed in `env/benchmarks`, and the FEV scorer uses `env/benchmark-fev` for its newer Datasets dependency. For custom environments, set `FORECAST_ANYTHING_BENCHMARK_PYTHON` and `FORECAST_ANYTHING_FEV_PYTHON` to their respective Python executables. Chronos-only benchmarks work without the TimesFM opt-in. Local runs download missing datasets and model weights into the Hugging Face cache. The TIME data is available under [CC BY-NC 4.0](https://huggingface.co/datasets/Real-TSF/TIME), and local TimesFM runs use the research checkpoint license.

### TimeRSI FEV-Bench pilot

The pilot uses FEV-Bench's monthly ERCOT electricity demand task, with 15 rolling cutoffs and a 12-month forecast horizon. On the WebUI, choose **FEV-Bench → Selected tasks → ERCOT electricity demand** to generate the TimesFM and Chronos comparison scores.

The standalone TimeRSI pilot runs on a Linux worker with an NVIDIA GPU. Follow the upstream setup for Docker, Claude Code, Vertex AI access, and an isolated Python 3.12 environment. From this repository, run the following command with that environment active. It downloads the same pinned public data and TimesFM checkpoint, runs the official TimeRSI task adapter, and saves the FEV metrics and artifact location to JSON. [TimeRSI setup](https://github.com/haoxin1998/TimeRSI/tree/76f73745874cae9587433801fa5865a8a228b549#environment)

```sh
python -m webui.benchmark_timersi --output timersi-ercot.json
```

## Market data and forecasts

- **Recent symbols:** The browser remembers your last 10 successfully loaded symbols. Pick one from **Recent symbols**, or reopen the dashboard to start with the most recent symbol.

- **Alpaca:** In the repository root, create `.secret` (or `.secrets`) with one `Endpoint: …`, `Key: …`, and `Secret: …` entry per line. Use `#` for comments. A paper trading endpoint is accepted, and historical downloads go to Alpaca's market-data host. A complete pair of `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` environment variables takes precedence. Restart the server after changing credentials. Kronos requests consolidated SIP minute bars through a 16-minute cutoff and builds regular-session OHLCV for every interval.
- **Alpaca date ranges:** Kronos suggests the earliest start date that fits the selected interval and the 8,000-bar chart limit, starting no earlier than January 1, 2016. It uses the exchange calendar, including holidays and early closes. You can enter a different start date. Alpaca’s 10,000-point limit applies per response page, and Kronos uses pagination for the underlying minute data. Long ranges can take longer on the first load.
- **Total intervals:** Enter a bar count to calculate the start date backward from the end date at the selected interval. For example, 100 with a 5-minute interval loads up to the latest 100 five-minute bars. Alpaca and Demo use trading sessions. For a CSV, the start date updates after loading the file. Editing the start date directly clears the bar count.
- **Demo:** Works without credentials. AAPL and other demo tickers use synthetic prices from January 2023 through December 2025.
- **CSV:** Select the symbol and interval and upload a CSV containing `timestamp` (or `timestamps` or `date`), `open`, `high`, `low`, `close`, and `volume`. Intraday timestamps identify bar **ends** and should include an offset. Naive timestamps are interpreted in New York time. A date-only daily bar is aligned to the scheduled session close.
- **Download history:** Use **Download CSV** above the price chart to save the loaded symbol’s OHLCV bars. The export preserves the bar-close timestamps, price basis, and interval of the loaded data.
- **Forecasts:** The dashboard defaults to **Latest complete bar** and shows the exact cutoff from the loaded chart. Reload history to update that cutoff, or choose **Historical replay** to enter an earlier date. For a reproducible replay, use daily Demo data for AAPL, cutoff 2025-09-30, 400 input bars, and five forecast bars. Saved runs keep their input bars, forecasts, actuals, and baseline scores in SQLite. Choose **Kronos-mini** for up to 2,048 input bars or **Kronos-small** and **Kronos-base** for up to 512. Kronos-mini is the dashboard default. Choose a model beside **Run forecast**. First use of each model can download its pinned weights and matching tokenizer. Kronos selects CUDA, MPS, or CPU automatically.
- **Replay price basis:** Alpaca split adjustments can reflect corporate actions after an old cutoff. Choose raw prices for point-in-time price analysis and inspect split markers when comparing error across a split.
- **Storage:** Set `KRONOS_RESEARCH_DIR` to put the cache, uploads, and run records in a different directory. The default is `webui/.research`.

### Model comparisons and experiments

- **Forecast:** Open **Compare models** below the model picker and check additional models. The chart overlays the successful forecasts on the same timestamps. Comparison runs share their input snapshot and can retry only failed models.
- **Fine-tune:** Choose a built-in checkpoint, data range, and a later validation end. **Preview data** shows the number of bars and windows in each split. The worker fine-tunes the predictor with its original tokenizer and verifies the best saved checkpoint before registering it. Training uses CUDA when available or CPU otherwise. Select **Run a backtest after training** to evaluate the new and original checkpoints on a third, later period.
- **Manage models:** Stock Fine-tune, Stock Backtest, and Time Series Fine-tune show their model registries. Expand a model to see the base checkpoint, full training filename or provider, training settings, validation results, and creation time. Enter **Source path** during training if you want to record the original path of a browser upload. New names include the base model and short dataset name, with an optional custom label.
- New models start unpublished. **Publish** makes them available to Forecast and Backtest. **Unpublish** removes them from selection, and **Delete model** permanently removes the checkpoint after confirmation. Saved results remain readable. Jobs that already accepted a model can finish, and their checkpoints can be deleted once those jobs finish. A fine-tune job can run its own held-out backtest before you publish. Existing checkpoints keep their prior availability.
- **Backtest:** Select one or more models and the test period. Each rolling forecast uses the bars available at its cutoff, and the result records observed prices, the last-close baseline, error by horizon, and data coverage. The optional long-only simulation enters at the next scheduled bar's open, exits at the final forecast bar's close, applies fees and slippage, and includes a buy-and-hold comparison. Prediction CSV and full JSON exports are available on completed runs.
- **Compare accuracy:** On Backtest, **Select all compatible models** includes the built-in models and fine-tuned checkpoints that match the interval, test start, and lookback. The table shows MAE, RMSE, MAPE, mean signed error, directional accuracy, scored bars, and baseline errors on shared test data. Select a horizon and metric to compare models in a bar chart and see how the metric changes across horizons.
- **Local jobs:** Forecast, training, and backtest jobs use one worker to limit simultaneous model memory use. New backtests allow up to 300 forecast windows per model. Increase **Forecast every (bars)** for longer ranges. Data snapshots, checkpoints, and experiment records are stored under `KRONOS_RESEARCH_DIR`. A Git ZIP transfers source code. Copy the research data directory separately when transferring saved jobs and fine-tuned models.
- **Company events:** Optionally set `KRONOS_EVENTS_CSV` to a local calendar with `symbol,date,type` columns. Use `earnings`, `dividend`, or `split` as the type and enable **Earnings & actions** on the chart. The calendar supplies chart annotations only.
- **Chart gaps:** Pick **Trading bars · hide gaps** under **Time axis** to space plotted bars evenly across nights, weekends, and holidays. **Elapsed time** shows the calendar gaps. Choose **Close + 20-bar moving average** under **Price view** to smooth the displayed price trend. These chart controls leave the source data and forecast unchanged.
- **Compare:** Enable **Compare** and pick a previous comparison symbol or choose **Add a symbol…**. The browser remembers successful comparisons and selects the most recent one when you return. The comparison chart aligns matching bars and shows both symbols' returns from the start of the overlap.
- **Smooth lines:** Enabled by default for price lines, overlays, forecasts, MACD and its signal, and the comparison chart. To draw volume as a curve, choose **Line** under **Volume view**. Clear **Smooth lines** for straight segments between the same data points.
- **Chart size and zoom:** Every chart has separate **Time +/−** and **Value +/−** controls. **Link time zoom** keeps Price, Volume, MACD, and the comparison chart on the same time window by default. **Auto-fit values** fits each pane to the visible data when the time window changes. Clear it to keep a fixed value scale while navigating time. **Fit** also works as a one-time action. Enable **Link value zoom** to apply the same relative magnification to each visible pane's own value scale. Use **Height** for more vertical space or **Expand charts** to use the full page width. Hover over a plot to mark that timestamp across the visible charts. The layout, heights, and zoom preferences are saved in the browser.

## REST API

The dashboard exposes a local REST API under `http://127.0.0.1:7070/api/research`.
It accepts only `localhost`/`127.0.0.1` hosts.

- `GET /api/research/health` — readiness probe.
- `GET /api/research/config` — sources, intervals, models, and provider status.
- `GET /api/research/openapi.json` — OpenAPI 3.1 description.
- `GET /api/research/docs` — self-contained HTML API reference.

Forecasts, comparisons, and backtests are asynchronous: `POST /forecasts` and
`POST /jobs/<kind>` return a run/job ID, and `GET /forecasts/<id>` or
`GET /jobs/<id>` reports `state` plus the result. See the OpenAPI document and
the agent skill (`.opencode/skills/kronos/SKILL.md`) for payloads and examples.

## MCP clients

Keep the dashboard running. The MCP adapter calls its research API, so a replay submitted by a chat client opens the same saved run in the browser.

Tools exposed: `get_config`, `list_models`, `search_symbols`, `get_history`,
`get_indicators`, `get_history_range`, `check_forecast_availability`,
`start_forecast`, `list_forecasts`, `get_run`, `start_comparison`,
`start_backtest`, `list_jobs`, `get_job`, `cancel_job`, and `retry_comparison`.

For OpenCode v2, use a local server in the repository's OpenCode configuration:

```json
{
  "mcp": {
    "servers": {
      "kronos": {
        "type": "local",
        "command": ["./.venv/bin/python", "-m", "webui.research_mcp"],
        "protocol": "legacy",
        "codemode": false
      }
    }
  }
}
```

Verify discovery with `opencode mcp list`. If the first call reports an empty list while the managed service starts, retry once it is running. Ask OpenCode to call `start_forecast` for AAPL with cutoff `2025-09-30` and source `demo`, then call `get_run` with the returned ID. Pass `model_key` to switch checkpoints, for example `kronos-mini`.

Start the loopback Streamable HTTP endpoint with:

```sh
.venv/bin/python -m webui.research_mcp --transport streamable-http
```

It listens at `http://127.0.0.1:7071/mcp`. Set `KRONOS_MCP_TOKEN` to require a bearer token. If the dashboard uses a different local URL, set `KRONOS_DASHBOARD_URL` in both processes. For ChatGPT staging, configure private connectivity and workspace authorization first. A shared deployment also needs provider approval for data display and redistribution.

Setup guides for Claude (Desktop, Code, apps) and ChatGPT (MCP connectors, Custom GPT Actions, Codex) are in [`docs/chatgpt-claude-setup.md`](../docs/chatgpt-claude-setup.md). A worked all-model TQQQ comparison is in [`docs/tqqq-forecast-walkthrough.md`](../docs/tqqq-forecast-walkthrough.md).

The optional **Research chat** page uses the OpenAI Responses API. Set `OPENAI_API_KEY` and `KRONOS_CHAT_MODEL` to enable it. The local chat agent uses the synthetic dataset, streams job progress, and links to saved replays.

Run the fixture-backed service and client tests from the repository root:

```sh
.venv/bin/python -m pytest -q tests/test_kronos_research.py tests/test_kronos_research_mcp.py
KRONOS_TEST_OPENCODE=1 .venv/bin/python -m pytest -q tests/test_kronos_opencode.py
```

## Original file-based UI

Web user interface for Kronos financial prediction model, providing intuitive graphical operation interface.

## ✨ Features

- **Multi-format data support**: Supports CSV, Feather and other financial data formats
- **Smart time window**: Fixed 400+120 data point time window slider selection
- **Real model prediction**: Integrated real Kronos model, supports multiple model sizes
- **Prediction quality control**: Adjustable temperature, nucleus sampling, sample count and other parameters
- **Multi-device support**: Supports CPU, CUDA, MPS and other computing devices
- **Comparison analysis**: Detailed comparison between prediction results and actual data
- **K-line chart display**: Professional financial K-line chart display

## 🚀 Quick Start

### Method 1: Start with Python script
```bash
cd webui
python run.py
```

### Method 2: Start with Shell script
```bash
cd webui
chmod +x start.sh
./start.sh
```

### Method 3: Start Flask application directly
```bash
cd webui
python app.py
```

After successful startup, visit http://localhost:7070

## 📋 Usage Steps

1. **Load data**: Select financial data file from data directory
2. **Load model**: Select Kronos model and computing device
3. **Set parameters**: Adjust prediction quality parameters
4. **Select time window**: Use slider to select 400+120 data point time range
5. **Start prediction**: Click prediction button to generate results
6. **View results**: View prediction results in charts and tables

## 🔧 Prediction Quality Parameters

### Temperature (T)
- **Range**: 0.1 - 2.0
- **Effect**: Controls prediction randomness
- **Recommendation**: 1.2-1.5 for better prediction quality

### Nucleus Sampling (top_p)
- **Range**: 0.1 - 1.0
- **Effect**: Controls prediction diversity
- **Recommendation**: 0.95-1.0 to consider more possibilities

### Sample Count
- **Range**: 1 - 5
- **Effect**: Generate multiple prediction samples
- **Recommendation**: 2-3 samples to improve quality

## 📊 Supported Data Formats

### Required Columns
- `open`: Opening price
- `high`: Highest price
- `low`: Lowest price
- `close`: Closing price

### Optional Columns
- `volume`: Trading volume
- `amount`: Trading amount (not used for prediction)
- `timestamps`/`timestamp`/`date`: Timestamp

## 🤖 Model Support

- **Kronos-mini**: 4.1M parameters, lightweight fast prediction
- **Kronos-small**: 24.7M parameters, balanced performance and speed
- **Kronos-base**: 102.3M parameters, high quality prediction

## 🖥️ GPU Acceleration Support

- **CPU**: General computing, best compatibility
- **CUDA**: NVIDIA GPU acceleration, best performance
- **MPS**: Apple Silicon GPU acceleration, recommended for Mac users

## ⚠️ Notes

- `amount` column is not used for prediction, only for display
- Time window is fixed at 400+120=520 data points
- Ensure data file contains sufficient historical data
- First model loading may require download, please be patient

## 🔍 Comparison Analysis

The system automatically provides comparison analysis between prediction results and actual data, including:
- Price difference statistics
- Error analysis
- Prediction quality assessment

## 🛠️ Technical Architecture

- **Backend**: Flask + Python
- **Frontend**: HTML + CSS + JavaScript
- **Charts**: Plotly.js
- **Data processing**: Pandas + NumPy
- **Model**: Hugging Face Transformers

## 📝 Troubleshooting

### Common Issues
1. **Port occupied**: Modify port number in app.py
2. **Missing dependencies**: Run `pip install -r requirements.txt`
3. **Model loading failed**: Check network connection and model ID
4. **Data format error**: Ensure data column names and format are correct

### Log Viewing
Detailed runtime information will be displayed in the console at startup, including model status and error messages.

## 📄 License

This project follows the license terms of the original Kronos project.

## 🤝 Contributing

Welcome to submit Issues and Pull Requests to improve this Web UI!

## 📞 Support

If you have questions, please check:
1. Project documentation
2. GitHub Issues
3. Console error messages
