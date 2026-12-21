---
name: kronos
description: Forecast Anything Stock — run local Kronos stock forecasts, model comparisons, and backtests through the Web UI, REST API, or MCP server.
version: 2.0.0
license: MIT
---

# Kronos / Forecast Anything Stock Skill

Use this skill when the user wants to research or forecast US equities with the
local Forecast Anything Stock WebUI (Kronos + optional Amazon Chronos / TimesFM).

## Table of contents

- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Data sources and rules](#data-sources-and-rules)
- [REST API](#rest-api)
  - [Market data](#market-data)
  - [Forecasts](#forecasts)
  - [Comparisons, backtests, and jobs](#comparisons-backtests-and-jobs)
  - [Models](#models)
  - [curl example](#curl-example)
- [MCP server](#mcp-server)
  - [Transports](#transports)
  - [Tools](#tools)
  - [OpenCode config](#opencode-config)
- [Agent workflow](#agent-workflow)
- [Troubleshooting](#troubleshooting)

## Architecture

```
Web UI  http://127.0.0.1:7070          Flask dashboard + SQLite research DB
   |
REST API  http://127.0.0.1:7070/api/research/*   OpenAPI at /openapi.json
   |
MCP server  stdio or http://127.0.0.1:7071/mcp   webui.research_mcp (calls REST)
```

- The **REST API** is the source of truth. It accepts browser requests only when
  the `Host` header is `localhost` or `127.0.0.1`.
- The **MCP server** is a thin adapter over the REST API. A forecast started by
  MCP appears in the same SQLite database and Web UI.
- The **skill** (this file) tells an agent when and how to use those tools.

## Quick start

Run from the repository root:

```sh
make setup-env     # one-time: Python 3.12 venv + dependencies
make up            # start dashboard on http://127.0.0.1:7070
make logs          # follow logs (Ctrl+C to exit)
make down          # stop dashboard
```

Container alternative:

```sh
make container-up    # builds and serves http://localhost:7070
make container-down
```

Keep the dashboard running whenever using the REST API or MCP server.

## Data sources and rules

| Source | Meaning |
| --- | --- |
| `demo` | Synthetic prices, AAPL and other tickers, 2023-01-03 to 2025-12-31. No credentials. |
| `alpaca` | Real SIP minute bars via Alpaca credentials; delayed 16 minutes. Requires `.secrets` or `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY`. |
| `csv` | Uploaded CSV (`timestamp` or `date`, `open`, `high`, `low`, `close`, `volume`). Requires `dataset_id` from `POST /uploads`. |

Important constraints:

- Stock forecasts require at least **32 input bars** (`MIN_FORECAST_INPUT_BARS`).
  If fewer are available, call `check_forecast_availability` or the REST
  `/forecasts/availability` endpoint and report the suggested cutoff.
- `lookback` cannot exceed the model context length:
  - `kronos-mini`: 2048
  - `kronos-small`, `kronos-base`, `chronos-3-base`, `chronos-3-small`: 512
  - `timesfm-3.0`: 2048 (requires `FORECAST_ANYTHING_TIMESFM=1` and optional deps)
  - `tuned-<32 hex>`: fine-tuned model context (usually the base model's limit)
- `mode: "replay"` requires `cutoff`; `mode: "latest"` must omit `cutoff`.
- Demo history ends `2025-12-31`; a later replay cutoff returns an error.
- `sample_count` is 1-20. Values above 1 request Monte Carlo samples and return
  `p10`/`p90` bands per forecast point (Kronos only).
- `adjustment` is `split` (default) or `raw`. CSV is always `raw`.
- Every answer must state the **data source** and the **cutoff** used. Demo
  prices are synthetic and not investment advice.
- Never present a forecast as guaranteed; include the signal and score when
  available.

## REST API

Base URL: `http://127.0.0.1:7070/api/research`

- `GET /health` — lightweight readiness check.
- `GET /config` — sources, intervals, models, defaults, Alpaca/TimesFM status.
- `GET /openapi.json` — OpenAPI 3.1 document.
- `GET /docs` — self-contained HTML API reference.

### Market data

- `GET /symbols?q=aapl` — search supported demo symbols.
- `GET /history?symbol=AAPL&source=demo&interval=1d&start=2025-09-01&end=2025-09-30`
  — bars, stats, indicators, events. Optional `adjustment`, `dataset_id`,
  `total_intervals`, `include_indicator_warmup`.
- `GET /history-range?interval=1d&end=2025-09-30&source=demo&total_intervals=100`
  — suggested earliest start date.
- `POST /indicators` — compute MACD/Bollinger for supplied closes.
- `POST /uploads` — multipart CSV upload (`file`, `symbol`, `interval`), max 5 MB.

### Forecasts

- `POST /forecasts` — queue a run (HTTP 202). Body:
  ```json
  {
    "symbol": "AAPL",
    "source": "demo",
    "interval": "1d",
    "mode": "replay",
    "cutoff": "2025-09-30",
    "lookback": 400,
    "horizon": 5,
    "model_key": "kronos-mini",
    "sample_count": 1
  }
  ```
- `POST /forecasts/availability` — same body shape; returns
  `available_bars`, `minimum_bars`, `suggested_cutoff`.
- `GET /forecasts/{run_id}` — poll until `state` is `completed` or `failed`.
  Result fields include `cutoff`, `model`, `model_revision`, `history`,
  `forecast[]` (`timestamp`, `close`, `baseline`, `actual`, `error`, optional
  `p10`/`p90`), `signal` (`side`, `predicted_return`, thresholds), and `score`
  (`model_mae`, `baseline_mae`, `comparable_bars`).
- `GET /forecasts` — 12 most recent runs.
- `GET /forecasts/{run_id}/predictions.csv?include_history=1` — CSV export.
- `GET /forecasts/{run_id}/summary.csv|summary.json|settings.json` — exports.

### Comparisons, backtests, and jobs

- `POST /jobs/comparison` — body is a forecast request plus `model_keys` (2-6).
- `POST /jobs/backtest` — body: `symbol`, `source`, `interval`, `model_keys`,
  `start`, `end`, optional `lookback` (default 64), `horizon` (5), `stride` (5),
  `adjustment`, `dataset_id`, thresholds, and `strategy`
  (`fee_bps`, `slippage_bps`, `capital`, `threshold_bps`).
- `POST /jobs/finetune` — fine-tune a Kronos checkpoint.
- `GET /jobs?kind=comparison|backtest|finetune` — recent jobs.
- `GET /jobs/{job_id}` — poll `state`, `progress`, and `result`.
  - Comparison `result.models[]` each has `key`, `state`, and `result`.
  - Backtest `result.models[]` each has `metrics[]`, `signal_summary`,
    `predictions[]`, `signals[]`, and optional `strategy`.
- `POST /jobs/{job_id}/cancel` — cancel queued/running job.
- `POST /jobs/{job_id}/retry` — retry failed models in a comparison.
- Exports: `/jobs/{job_id}/predictions.csv`, `summary.csv`, `summary.json`,
  `settings.json`, `signal-summary.csv`, `report.json`.

### Models

- `GET /models` — fine-tuned model registry.
- `GET /models/{model_key}`, `PATCH /models/{model_key}` (`{"published": true}`),
  `DELETE /models/{model_key}`.

### curl example

```sh
curl -s http://127.0.0.1:7070/api/research/config

curl -s -X POST http://127.0.0.1:7070/api/research/forecasts \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"AAPL","source":"demo","interval":"1d","mode":"replay",
       "cutoff":"2025-09-30","lookback":400,"horizon":5,"model_key":"kronos-mini"}'

curl -s http://127.0.0.1:7070/api/research/forecasts/<run_id>
```

## MCP server

Module: `webui.research_mcp`. Requires the dashboard to be running.

### Transports

Local stdio (recommended for desktop clients):

```sh
./.venv/bin/python -m webui.research_mcp
```

Loopback Streamable HTTP:

```sh
KRONOS_MCP_TOKEN='replace-with-a-long-random-token' \
  ./.venv/bin/python -m webui.research_mcp --transport streamable-http
```

- URL: `http://127.0.0.1:7071/mcp`
- Set `KRONOS_DASHBOARD_URL` if the dashboard is not on port 7070.
- Always set `KRONOS_MCP_TOKEN` before exposing the HTTP endpoint through a
  tunnel or proxy; it requires `Authorization: Bearer <token>`.
- The server refuses to bind a non-loopback `--host`.

### Tools

| Tool | Purpose |
| --- | --- |
| `get_config` | Dashboard defaults, sources, models, provider status. |
| `list_models` | Built-in/published models and full fine-tuned registry. |
| `search_symbols(query)` | Search supported demo tickers. |
| `get_history(symbol, start, end, ...)` | Coverage, stats, 5 latest bars. |
| `get_indicators(symbol, start, end, ...)` | Latest MACD, Bollinger, volume. |
| `get_history_range(interval, end, ...)` | Suggested start date for a bar budget. |
| `check_forecast_availability(...)` | Available bars and suggested cutoff. |
| `start_forecast(...)` | Queue a forecast (supports `sample_count`, thresholds). |
| `list_forecasts()` | Recent forecast runs. |
| `get_run(run_id)` | Poll a forecast run; omits bulky history. |
| `start_comparison(symbol, model_keys, ...)` | Queue a 2-6 model comparison. |
| `start_backtest(symbol, model_keys, start, end, ...)` | Queue a walk-forward backtest. |
| `list_jobs(kind?)` | Recent jobs. |
| `get_job(job_id, include_predictions?)` | Poll a job; predictions omitted by default. |
| `cancel_job(job_id)` | Cancel a queued/running job. |
| `retry_comparison(job_id)` | Retry failed models in a comparison. |

### OpenCode config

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

Claude and ChatGPT setup instructions are in
[`docs/chatgpt-claude-setup.md`](../../../docs/chatgpt-claude-setup.md).

## Agent workflow

1. Confirm the dashboard is running (`GET /health` or `get_config`).
2. Resolve the request:
   - Unknown ticker → `search_symbols`.
   - Short or missing history → `check_forecast_availability` and report
     `suggested_cutoff` instead of guessing.
   - Comparison → `start_comparison`; walk-forward evaluation → `start_backtest`.
3. Queue the run/job, then poll `get_run` / `get_job` with a short delay until
   `state` is terminal. Do not loop tightly.
4. Report:
   - source label (`Demo · synthetic prices`, `Alpaca · SIP · delayed`, or
     `Uploaded CSV`), effective cutoff, model name/revision;
   - final predicted close, predicted return, and signal (`Buy`/`Sell`/`Hold`);
   - for replays/backtests, MAE vs the last-value baseline and sample size;
   - for Monte Carlo, p10/p90 range;
   - any failed models in a comparison.
5. Include the dashboard link (`chart_url`) when returning a saved run.

Reproducible demo recipe:

```text
AAPL, source=demo, interval=1d, mode=replay, cutoff=2025-09-30,
lookback=400, horizon=5, model_key=kronos-mini
```

For a complete all-model TQQQ comparison with Alpaca data, prompts, and real
results, see
[`docs/tqqq-forecast-walkthrough.md`](../../../docs/tqqq-forecast-walkthrough.md).

## Troubleshooting

- **403 "available on the local machine"** — the REST API was called with a
  non-localhost `Host` header. Use `http://127.0.0.1:7070` or
  `http://localhost:7070`, or run MCP locally and tunnel the MCP endpoint.
- **400 validation error** — check dates, `mode`/`cutoff` pairing, model context
  length, and CSV `dataset_id`.
- **"Found N of M input bars"** — not enough history. Use a later cutoff,
  shorter interval, `allow_short_lookback`, or another source.
- **MCP cannot reach API** — start the dashboard (`make up`) or set
  `KRONOS_DASHBOARD_URL`.
- **Chronos/TimesFM unavailable** — install optional runtimes:
  `make setup-chronos` / `make setup-timesfm` (see `webui/README.md`).
- **First forecast is slow** — checkpoints download from Hugging Face on first
  use and are cached locally.
