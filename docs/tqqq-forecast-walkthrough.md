# Forecasting TQQQ with All Models Using the Kronos Skill — Step-by-Step

This walkthrough shows how to use an OpenCode chat with the **Kronos skill**
(`.opencode/skills/kronos/SKILL.md`) to compare **all six built-in models** on
**TQQQ** (ProShares UltraPro QQQ, a 3x leveraged Nasdaq-100 ETF) through the
local Forecast Anything Stock service:

- Kronos-mini, Kronos-small, Kronos-base
- Amazon Chronos-3 Base, Amazon Chronos-3 Small
- Google TimesFM 3.0

It includes the exact prompt to paste, what the agent does behind the scenes,
and two real completed TQQQ comparisons from this repository: a latest-bar
forecast and a historical replay scored against actual bars.

> **Not investment advice.** TQQQ is a leveraged ETF and is much more volatile
> than QQQ. Forecasts are probabilistic model output, not guarantees. Alpaca
> data is delayed, and the `demo` source is synthetic.

## Table of contents

- [What you will build](#what-you-will-build)
- [Before you start](#before-you-start)
- [Step 1: Start the Forecast Anything service](#step-1-start-the-forecast-anything-service)
- [Step 2: Make the Kronos skill available in this chat](#step-2-make-the-kronos-skill-available-in-this-chat)
- [Step 3: Confirm TQQQ data is available](#step-3-confirm-tqqq-data-is-available)
- [Step 4: Ask the chat for the all-model TQQQ forecast](#step-4-ask-the-chat-for-the-all-model-tqqq-forecast)
- [Step 5: Watch what the agent does](#step-5-watch-what-the-agent-does)
- [Step 6: Read the comparison result](#step-6-read-the-comparison-result)
- [Worked example: all-model TQQQ comparison](#worked-example-all-model-tqqq-comparison)
  - [Latest-bar forecast](#latest-bar-forecast)
  - [Replay accuracy check](#replay-accuracy-check)
- [Step 7: Open the comparison and export the data](#step-7-open-the-comparison-and-export-the-data)
- [Optional variations](#optional-variations)
  - [Backtest all models over a historical range](#backtest-all-models-over-a-historical-range)
  - [Single-model forecast](#single-model-forecast)
  - [Increase the Monte Carlo range](#increase-the-monte-carlo-range)
  - [Use an uploaded CSV instead of Alpaca](#use-an-uploaded-csv-instead-of-alpaca)
- [Troubleshooting](#troubleshooting)
- [Safety and data notes](#safety-and-data-notes)

## What you will build

A local, repeatable TQQQ comparison that:

1. reads real daily bars from Alpaca (or an uploaded CSV);
2. runs all six built-in models on one shared input snapshot for the next five
   trading days;
3. saves the comparison job in the WebUI's SQLite research database;
4. returns each model's predicted closes, p10/p90 range, Buy/Sell/Hold signal,
   and a comparison page;
5. optionally scores each model against actual bars with a replay or backtest.

The chat does not do the math itself. It calls the local REST API (directly or
through the MCP server), then explains the saved comparison.

## Before you start

Run these checks from the repository root.

| Requirement | Check |
| --- | --- |
| Python environment | `.venv/bin/python --version` (Python 3.12) |
| Dashboard code | `git log -1 --oneline` |
| Alpaca credentials | `.secrets` with `Key` and `Secret`, or `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` |
| Kronos skill | `.opencode/skills/kronos/SKILL.md` exists |
| All models installed | See the model setup commands below |

TQQQ is **not** in the built-in `demo` symbol list (the demo includes AAPL,
AMZN, GOOGL, META, MSFT, NVDA, QQQ, SPY, and TSLA). Use `source: "alpaca"` or
an uploaded CSV for TQQQ. Do not substitute QQQ demo data and call it TQQQ.

If the environment is new:

```sh
make setup-env
make download-models    # Kronos checkpoints and tokenizers
make setup-chronos      # Amazon Chronos environment in env/chronos
make setup-timesfm      # optional Google TimesFM dependencies
```

`make up` also installs TimesFM if it is missing and enables it with
`FORECAST_ANYTHING_TIMESFM=1`. If you skip these steps, the comparison still
runs, but models whose runtime is unavailable show a failure in
`result.models[].error`.

Check the catalog and runtimes:

```sh
curl -s http://127.0.0.1:7070/api/research/config
```

The response should list `kronos-mini`, `kronos-small`, `kronos-base`,
`chronos-3-base`, `chronos-3-small`, and `timesfm-3.0`, with
`alpaca_ready: true` and `timesfm_status: null` (null means TimesFM is ready).
For Chronos, confirm the worker environment exists:

```sh
env/chronos/bin/python -c "import chronos; print('chronos ready')"
```

`.secrets` is read automatically. A minimal file looks like this (use your own
values; never commit it):

```text
Key=YOUR_ALPACA_KEY
Secret=YOUR_ALPACA_SECRET
```

The optional `Endpoint` key is for an Alpaca-compatible endpoint. The service
requires an official HTTPS Alpaca endpoint.

## Step 1: Start the Forecast Anything service

```sh
make up
```

Expected output:

```text
Forecast Anything WebUI is running at http://127.0.0.1:7070
```

Verify the REST service:

```sh
curl -s http://127.0.0.1:7070/api/research/health
# {"status":"ok"}
```

If the dashboard was already running from an older checkout, restart it so the
new routes are loaded:

```sh
make down
make up
```

Keep the service running. `make logs` follows the server log and `make down`
stops it.

## Step 2: Make the Kronos skill available in this chat

OpenCode discovers skills under `.opencode/skills/`. The skill is loaded when a
request matches its description, or you can ask for it explicitly:

```text
Use the kronos skill.
```

If you want the agent to call MCP tools directly, add the local server to your
OpenCode configuration:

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

Verify discovery:

```sh
opencode mcp list
```

If MCP is not configured, the skill still works: the agent uses the same
operations through the REST API (as this walkthrough does). With MCP
configured, the agent calls tools such as `check_forecast_availability`,
`start_comparison`, and `get_job` directly.

## Step 3: Confirm TQQQ data is available

Ask the chat:

```text
Use the kronos skill to check TQQQ forecast availability with Alpaca daily
bars, the latest complete bar, 400 input bars, and a 5-day horizon.
```

The agent calls `check_forecast_availability` (MCP) or
`POST /api/research/forecasts/availability` (REST) with:

```json
{
  "symbol": "TQQQ",
  "source": "alpaca",
  "interval": "1d",
  "mode": "latest",
  "lookback": 400,
  "horizon": 5,
  "model_key": "kronos-mini"
}
```

Expected shape:

```json
{
  "available_bars": 495,
  "minimum_bars": 32,
  "suggested_cutoff": null
}
```

`available_bars` above 32 means there is enough history. If the value is below
32, the agent should report `suggested_cutoff` or ask you to choose a later
cutoff, a shorter interval, or `allow_short_lookback`.

The availability check is independent of `model_keys`: all six built-in models
accept `lookback: 400` because the smallest context window is 512 bars
(Kronos-small, Kronos-base, Chronos-3 Base, Chronos-3 Small) and the largest is
2048 (Kronos-mini, TimesFM 3.0).

You can also run the check yourself:

```sh
curl -s -X POST http://127.0.0.1:7070/api/research/forecasts/availability \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"TQQQ","source":"alpaca","interval":"1d","mode":"latest",
       "lookback":400,"horizon":5,"model_key":"kronos-mini"}'
```

## Step 4: Ask the chat for the all-model TQQQ forecast

Paste this prompt:

```text
Use the kronos skill to compare ALL built-in models for a TQQQ forecast.

Use Alpaca daily bars, the latest complete bar, 400 input bars, horizon 5,
sample_count 5, and every built-in model:
kronos-mini, kronos-small, kronos-base, chronos-3-base, chronos-3-small,
timesfm-3.0.

Report the data source, cutoff, last close, each model's final predicted close,
p10/p90 range, predicted return, Buy/Sell/Hold signal, and the comparison link.
```

The agent turns this into a comparison request equivalent to:

```json
{
  "symbol": "TQQQ",
  "source": "alpaca",
  "interval": "1d",
  "mode": "latest",
  "lookback": 400,
  "horizon": 5,
  "sample_count": 5,
  "model_keys": [
    "kronos-mini",
    "kronos-small",
    "kronos-base",
    "chronos-3-base",
    "chronos-3-small",
    "timesfm-3.0"
  ]
}
```

A comparison accepts **2–6 models** on a shared input snapshot. The six
built-in models fit exactly. If your registry has published fine-tuned
`tuned-<32 hex>` models, include them in `model_keys` in place of built-ins;
you cannot exceed six models in one comparison.

To score accuracy, use **replay** mode with a fixed cutoff that has later bars
available:

```text
Use the kronos skill to compare all six built-in models on a TQQQ replay.

Use Alpaca daily bars, cutoff 2025-09-30, 400 input bars, horizon 5, and
sample_count 5. Report each model's final predicted close, p10/p90 range,
Buy/Sell/Hold signal, and MAE versus the last-close baseline.
```

A replay lets the service score each forecast against actual bars, so every
model's `score` contains `model_mae`, `baseline_mae`, and `comparable_bars`.
A latest-bar comparison has no future actuals yet, so its scores are empty.

## Step 5: Watch what the agent does

For an all-model comparison, the agent follows the skill's workflow:

1. **Check the service** — `GET /api/research/health` or `get_config`.
2. **Check inputs** — `check_forecast_availability` or
   `POST /api/research/forecasts/availability`.
3. **Queue the comparison** — `start_comparison` or
   `POST /api/research/jobs/comparison`. The response is HTTP 202 with a
   32-character job ID and `state: "queued"`.
4. **Poll** — `get_job` or `GET /api/research/jobs/{job_id}` until the state is
   `completed`, `failed`, or `cancelled`. Progress messages name the model
   currently running. Do not poll in a tight loop.
5. **Report** — source, cutoff, per-model forecast/signal/score, any failed
   models, and the comparison page URL.

With MCP, the calls look like this:

```text
check_forecast_availability(symbol="TQQQ", interval="1d", source="alpaca",
                            lookback=400, horizon=5, model_key="kronos-mini")
start_comparison(symbol="TQQQ", interval="1d", source="alpaca",
                 lookback=400, horizon=5, sample_count=5,
                 model_keys=["kronos-mini", "kronos-small", "kronos-base",
                             "chronos-3-base", "chronos-3-small", "timesfm-3.0"])
get_job(job_id="<returned id>")
```

Without MCP, the same steps use `curl` or the REST API. For example:

```sh
curl -s -X POST http://127.0.0.1:7070/api/research/jobs/comparison \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"TQQQ","source":"alpaca","interval":"1d","mode":"latest",
       "lookback":400,"horizon":5,"sample_count":5,
       "model_keys":["kronos-mini","kronos-small","kronos-base",
                     "chronos-3-base","chronos-3-small","timesfm-3.0"]}'
```

## Step 6: Read the comparison result

A completed comparison job returns `result.models[]`. Each entry has:

| Field | Meaning |
| --- | --- |
| `key` / `name` | Model key (`kronos-mini`, `chronos-3-base`, …) and display name. |
| `state` | `completed` or `failed` for that model. |
| `error` | Failure reason when `state` is `failed`; otherwise `null`. |
| `result.cutoff` | Timestamp of the last input bar shared by all models. |
| `result.model` / `result.model_revision` | Hugging Face checkpoint and pinned revision. |
| `result.model_runtime` | Runtime for provider models (for example `cuda` or `torch`). |
| `result.history[-1].close` | Last observed close at the cutoff. |
| `result.forecast[]` | One row per future bar: `timestamp`, `close`, `p10`, `p90`, `baseline`. |
| `result.signal.side` | `Buy`, `Sell`, or `Hold` from the final forecast versus the baseline and thresholds. |
| `result.signal.predicted_return` | Final predicted close divided by the cutoff close, minus 1. |
| `result.score.model_mae` | Mean absolute error versus actual bars (replay/backtest only). |
| `result.score.baseline_mae` | Error of the last-close baseline on the same bars. |

How to interpret it:

- The **point forecast** is `result.forecast[].close`.
- The **p10/p90 range** shows model uncertainty. Kronos uses `sample_count`
  Monte Carlo samples; Chronos-3 and TimesFM return their own quantile
  forecasts.
- Kronos sampling is stochastic when `sample_count > 1`, so rerunning a Kronos
  forecast can change its point path and signal. Compare p10/p90 bands rather
  than treating one rerun as a fixed prediction.
- The **signal** is rule-based, not a recommendation. The default thresholds
  are 100 bps (1%) for both Buy and Sell.
- **Model disagreement is information.** When one model says Buy and another
  says Sell on the same inputs, the ensemble does not have a consensus. Report
  the spread instead of picking the model that matches your view.
- A **null score** on a latest-bar comparison is normal: the future has not
  happened yet. Use a replay or backtest to measure accuracy.

## Worked example: all-model TQQQ comparison

Both jobs below were completed in this repository on **2026-12-20** against
Alpaca SIP daily bars. All six models completed; none failed.

### Latest-bar forecast

| Item | Value |
| --- | --- |
| Job ID | `64b18b2e6e5c4de7875849f3b6f23c37` |
| Kind | `comparison` |
| Source | Alpaca SIP, delayed |
| Interval | `1d` |
| Cutoff | `2026-12-18T21:00:00+00:00` (Friday close) |
| Last close | **$53.90** |
| Input bars | 400 |
| Horizon | 5 trading days |
| Monte Carlo samples | 5 (Kronos models; Chronos/TimesFM use model quantiles) |
| Models completed | 6 of 6 |
| Comparison page | <http://127.0.0.1:7070/research/comparisons/64b18b2e6e5c4de7875849f3b6f23c37> |

Final forecast per model:

| Model | Final predicted close | Predicted return | Signal | Final p10 | Final p90 |
| --- | ---: | ---: | --- | ---: | ---: |
| Kronos-mini (`kronos-mini`) | $51.98 | -3.57% | Sell | $47.39 | $56.12 |
| Kronos-small (`kronos-small`) | $51.04 | -5.30% | Sell | $49.30 | $51.56 |
| Kronos-base (`kronos-base`) | $57.38 | +6.45% | Buy | $53.66 | $60.87 |
| Amazon Chronos-3 Base (`chronos-3-base`) | $53.33 | -1.06% | Sell | $42.49 | $63.84 |
| Amazon Chronos-3 Small (`chronos-3-small`) | $53.57 | -0.62% | Hold | $43.10 | $63.84 |
| Google TimesFM 3.0 (`timesfm-3.0`) | $54.35 | +0.84% | Hold | $46.25 | $62.52 |

Full predicted close path:

| Target (UTC) | kronos-mini | kronos-small | kronos-base | chronos-3-base | chronos-3-small | timesfm-3.0 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-12-21 21:00 | $50.13 | $50.87 | $53.07 | $53.46 | $53.89 | $54.25 |
| 2026-12-22 21:00 | $50.59 | $52.32 | $55.64 | $53.44 | $53.77 | $54.31 |
| 2026-12-23 21:00 | $50.98 | $52.55 | $55.89 | $53.59 | $53.86 | $54.50 |
| 2026-12-24 18:00 | $51.99 | $51.47 | $57.56 | $53.75 | $53.82 | $54.45 |
| 2026-12-28 21:00 | $51.98 | $51.04 | $57.38 | $53.33 | $53.57 | $54.35 |

Notes on this example:

- The models disagree: three say **Sell**, one says **Buy**, and two say
  **Hold**. There is no consensus.
- Kronos-base is the outlier on the upside (+6.45%), while Kronos-mini and
  Kronos-small expect declines of -3.57% and -5.30%.
- The Chronos-3 models have much wider final p10/p90 bands (roughly $42–$64)
  than Kronos-small (roughly $49–$52), reflecting different uncertainty
  estimates.
- `2026-12-24` is an early-close session (18:00 UTC), and the series skips the
  weekend and Christmas holiday.
- Scores are empty because this is a latest-bar comparison. The replay below
  shows how to score all six models on actual bars.
- A previous single-model Kronos-mini run on the same cutoff produced a
  different result because Monte Carlo sampling is stochastic. Treat the p10/p90
  band, not a single point forecast, as the uncertainty estimate.

### Replay accuracy check

This comparison uses a fixed historical cutoff, so actual bars exist for all
five forecast dates.

| Item | Value |
| --- | --- |
| Job ID | `c94c43e3de064a3a8284bcc77a29c64b` |
| Kind | `comparison` |
| Source | Alpaca SIP, delayed |
| Cutoff | `2025-09-30T20:00:00+00:00` |
| Last close at cutoff | **$51.70** |
| Last actual close (2025-10-07) | **$52.65** |
| Input bars | 400 |
| Horizon | 5 trading days |
| Scored bars per model | 5 |
| Comparison page | <http://127.0.0.1:7070/research/comparisons/c94c43e3de064a3a8284bcc77a29c64b> |

Accuracy per model:

| Model | Final predicted | Actual final | Signal | MAE | Baseline MAE | MAE improvement |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| Kronos-mini (`kronos-mini`) | $49.63 | $52.65 | Sell | 2.92 | 1.10 | -165.4% |
| Kronos-small (`kronos-small`) | $48.58 | $52.65 | Sell | 3.13 | 1.10 | -184.8% |
| Kronos-base (`kronos-base`) | $45.58 | $52.65 | Sell | 4.95 | 1.10 | -350.0% |
| Amazon Chronos-3 Base (`chronos-3-base`) | $52.01 | $52.65 | Hold | 0.89 | 1.10 | +19.0% |
| Amazon Chronos-3 Small (`chronos-3-small`) | $52.03 | $52.65 | Hold | 0.94 | 1.10 | +14.8% |
| Google TimesFM 3.0 (`timesfm-3.0`) | $51.63 | $52.65 | Hold | 1.05 | 1.10 | +4.4% |
| Last-value baseline | — | — | — | 1.10 | 1.10 | 0.0% |

Notes on this example:

- The **last-value baseline** predicts the cutoff close ($51.70) for every
  future bar. It is the benchmark to beat; a negative improvement means the
  model did worse than doing nothing.
- On this single five-bar window, **Amazon Chronos-3 Base** had the lowest MAE
  (0.89), followed by Chronos-3 Small (0.94) and TimesFM 3.0 (1.05). All three
  beat the baseline. The Kronos models predicted a decline while TQQQ rose, so
  their MAE was worse than the baseline.
- Five bars is a tiny sample. A single replay window is an illustration, not a
  verdict on any model. Use a walk-forward backtest over many windows before
  drawing conclusions.

## Step 7: Open the comparison and export the data

Open the comparison page directly:

```text
http://127.0.0.1:7070/research/comparisons/<job_id>
```

Comparison jobs do not return a `chart_url` field; use the URL above.

Export predictions for any completed comparison (latest or replay):

```sh
curl -s -o tqqq-all-models-predictions.csv \
  http://127.0.0.1:7070/api/research/jobs/<job_id>/predictions.csv
```

Replay comparisons also support summary and settings exports:

```sh
# Use the replay job ID for these three endpoints
curl -s -o tqqq-all-models-summary.csv \
  http://127.0.0.1:7070/api/research/jobs/<replay_job_id>/summary.csv

curl -s http://127.0.0.1:7070/api/research/jobs/<replay_job_id>/summary.json

curl -s http://127.0.0.1:7070/api/research/jobs/<replay_job_id>/settings.json
```

`summary.csv` includes `scored_rows`, `mae`, `rmse`, `mape_pct`, and improvement
percentages versus the baseline, plus the signal and predicted return. The
latest-bar comparison only supports `predictions.csv`; requesting its summary
returns HTTP 409 because there are no actual bars to score yet.

## Optional variations

### Backtest all models over a historical range

```text
Use the kronos skill to backtest TQQQ with Alpaca daily bars from 2025-01-01
to 2025-12-31, lookback 64, horizon 5, stride 5, using all six built-in models.
Report MAE, directional accuracy, and the baseline comparison.
```

This queues `start_backtest` / `POST /api/research/jobs/backtest` and returns
per-window metrics, predictions, signals, and an optional long-only strategy
simulation. Backtest exports include `report.json` and `signal-summary.csv`.

### Single-model forecast

You can still forecast with one model:

```text
Use the kronos skill to forecast TQQQ for the next 5 trading days with
kronos-mini, Alpaca daily bars, the latest complete bar, 400 input bars,
horizon 5, and 5 Monte Carlo samples.
```

This uses `start_forecast` / `POST /api/research/forecasts` and returns a
`chart_url` for the saved single run.

### Increase the Monte Carlo range

Set `sample_count` up to 20. Higher values give a more stable p10/p90 band for
Kronos models but take longer. Chronos-3 and TimesFM ignore `sample_count` and
return their own quantiles. For a quick check, keep `sample_count: 1`.

### Use an uploaded CSV instead of Alpaca

If you do not have Alpaca credentials, upload a TQQQ OHLCV CSV:

```sh
curl -s -X POST http://127.0.0.1:7070/api/research/uploads \
  -F file=@TQQQ.csv \
  -F symbol=TQQQ \
  -F interval=1d
```

Use the returned `dataset_id` with `source: "csv"` in the comparison request.
The CSV needs `timestamp` (or `date`), `open`, `high`, `low`, `close`, and
`volume`, and must be at most 5 MB.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `TQQQ` is not found in the demo list | TQQQ is not a demo symbol. Use `source: "alpaca"` or upload a CSV. |
| `alpaca_ready` is false | Add valid `Key`/`Secret` values to `.secrets`, or set `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY`, then restart the service. |
| `403 ... available on the local machine` | Call the API through `localhost` or `127.0.0.1`; do not use a non-local `Host` header. |
| `Found N of 400 input bars` | Not enough history. Use a later cutoff, a shorter interval, or `allow_short_lookback: true`. |
| The agent says it cannot reach the API | Start the dashboard with `make up`, or set `KRONOS_DASHBOARD_URL` for the MCP process. |
| MCP tools do not appear in OpenCode | Check the `mcp.servers` config and run `opencode mcp list`; the dashboard must be running. |
| One model failed in the comparison | Read `result.models[].error`. Other models still complete. Fix the runtime, then retry with `retry_comparison(job_id)` or `POST /api/research/jobs/<job_id>/retry`. |
| Chronos or TimesFM is unavailable | Run `make setup-chronos` / `make setup-timesfm` and restart the service. Check `/api/research/config` for the model list and `timesfm_status`. |
| The comparison rejects more than six models | Comparisons accept 2–6 `model_keys`. Choose the six you want, or run a second comparison. |
| The first forecast is slow | Checkpoints download from Hugging Face on first use and are cached afterward. |
| The cutoff is older than today | Alpaca returns the latest complete bar. During weekends, holidays, or before the session closes, the cutoff is the previous trading day. |
| The score is null | A latest-bar comparison has no future actuals yet. Use replay or backtest for accuracy metrics. |
| Summary export returns HTTP 409 | Summary/settings exports require a completed replay comparison. Latest-bar comparisons only export `predictions.csv`. |
| Rerunning a Kronos forecast gives different numbers | Monte Carlo sampling is stochastic when `sample_count > 1`. Increase `sample_count` or compare p10/p90 bands. |

## Safety and data notes

- **Not investment advice.** Kronos, Chronos, and TimesFM forecasts are
  statistical model output. TQQQ is a 3x leveraged ETF; losses can be large and
  rapid.
- **Source matters.** `demo` data is synthetic. `alpaca` data is real but
  delayed. Uploaded CSV data is whatever you provide.
- **Report the cutoff.** A forecast is only meaningful relative to its last
  input bar. The agent should always state the source, cutoff, and models.
- **Model disagreement is not a signal.** Report the range of views and the
  p10/p90 bands; do not present one model as the winner without out-of-sample
  evidence.
- **Scores need the future.** Use a replay cutoff with later bars, or a
  walk-forward backtest, before comparing MAE or directional accuracy. One
  replay window is a small sample.
- **Keep the service local.** The REST API is loopback-only and the MCP HTTP
  transport should stay on `127.0.0.1` unless you add an authenticated proxy.
