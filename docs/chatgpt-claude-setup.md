# Using the Kronos skill with ChatGPT and Claude

This guide explains how to connect the Forecast Anything Stock skill, the
MCP server, and the REST API to **Claude** (Desktop, Claude Code, Claude apps)
and **ChatGPT** (connectors / Custom GPT Actions).

For a worked end-to-end example, see
[Forecasting TQQQ with All Models Using the Kronos Skill](tqqq-forecast-walkthrough.md).

## Table of contents

- [How the pieces fit together](#how-the-pieces-fit-together)
- [Prerequisites](#prerequisites)
- [Claude setup](#claude-setup)
  - [1. Claude Desktop — local MCP (recommended)](#1-claude-desktop--local-mcp-recommended)
  - [2. Claude Code — local MCP + skill](#2-claude-code--local-mcp--skill)
  - [3. Claude apps / Claude.ai — remote MCP + skill upload](#3-claude-apps--claudeai--remote-mcp--skill-upload)
  - [Claude remote MCP from Claude Code](#claude-remote-mcp-from-claude-code)
- [ChatGPT setup](#chatgpt-setup)
  - [Option A — MCP connector (recommended)](#option-a--mcp-connector-recommended)
  - [Option B — Custom GPT Action using the REST OpenAPI spec](#option-b--custom-gpt-action-using-the-rest-openapi-spec)
  - [Option C — Skill-only (no connector)](#option-c--skill-only-no-connector)
  - [OpenAI Codex CLI (optional)](#openai-codex-cli-optional)
- [Skill contents at a glance](#skill-contents-at-a-glance)
- [Verify everything works](#verify-everything-works)
- [Troubleshooting](#troubleshooting)

## How the pieces fit together

```
Claude / ChatGPT
   │  (skill instructions: when and how to forecast)
   ▼
MCP server (stdio locally, or Streamable HTTP via HTTPS tunnel)
   │  calls http://127.0.0.1:7070/api/research/*
   ▼
Forecast Anything Stock WebUI + SQLite research database
```

- The **skill** is `.opencode/skills/kronos/SKILL.md`. It teaches the model the
  workflow, constraints, and how to report results.
- The **MCP server** (`webui.research_mcp`) exposes 16 tools for history,
  indicators, forecasts, comparisons, backtests, and jobs.
- The **REST API** (`/api/research/*`) is the local service the MCP server
  calls. OpenAPI is served at `/api/research/openapi.json` and a human-readable
  reference at `/api/research/docs`.
- The REST API accepts only `Host: localhost` or `Host: 127.0.0.1`. Cloud
  clients cannot call `127.0.0.1` directly; use a tunnel to the MCP server
  (recommended) or a proxy that rewrites the `Host` header for REST.

## Prerequisites

Run from the repository root (`/path/to/Kronos` below):

```sh
make setup-env     # once: Python 3.12 venv and dependencies
make up            # dashboard on http://127.0.0.1:7070
curl -s http://127.0.0.1:7070/api/research/health
# {"status":"ok"}
```

Keep `make up` running in a terminal (or use `make container-up`).

For remote/cloud clients you also need:

- An HTTPS tunnel such as `cloudflared` or `ngrok`.
- A strong bearer token for the MCP HTTP endpoint:

```sh
export KRONOS_MCP_TOKEN="$(openssl rand -hex 32)"
echo "$KRONOS_MCP_TOKEN"
```

> **Security:** The REST API has no built-in authentication and the MCP HTTP
> endpoint is unauthenticated if `KRONOS_MCP_TOKEN` is unset. Never expose
> either endpoint publicly without a token or an authenticating proxy. Stop
> tunnels when finished. Demo prices are synthetic and not investment advice.

---

## Claude setup

### 1. Claude Desktop — local MCP (recommended)

Claude Desktop can start the stdio MCP server directly, with no tunnel.

1. Start the dashboard: `make up`.
2. Edit `claude_desktop_config.json`:
   - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
   - Windows: `%APPDATA%\Claude\claude_desktop_config.json`
   - Linux: `~/.config/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "kronos": {
      "command": "/path/to/Kronos/.venv/bin/python",
      "args": ["-m", "webui.research_mcp"],
      "env": {
        "PYTHONPATH": "/path/to/Kronos",
        "KRONOS_DASHBOARD_URL": "http://127.0.0.1:7070"
      }
    }
  }
}
```

3. Fully restart Claude Desktop.
4. Confirm the `kronos` server and its tools appear in the tools/connectors menu.
5. Ask Claude:

```text
Use the kronos tools to check AAPL forecast availability for a replay cutoff
of 2025-09-30 using the demo source, then run a 5-day forecast with
kronos-mini and summarize the predicted close, signal, and score.
```

> `PYTHONPATH` is required because Claude Desktop does not guarantee the
> repository is the working directory. Use absolute paths.

### 2. Claude Code — local MCP + skill

Register the MCP server:

```sh
claude mcp add kronos \
  --env PYTHONPATH=/path/to/Kronos \
  --env KRONOS_DASHBOARD_URL=http://127.0.0.1:7070 \
  -- /path/to/Kronos/.venv/bin/python -m webui.research_mcp
```

Or add a project `.mcp.json` in the repository root:

```json
{
  "mcpServers": {
    "kronos": {
      "command": "/path/to/Kronos/.venv/bin/python",
      "args": ["-m", "webui.research_mcp"],
      "env": {
        "PYTHONPATH": "/path/to/Kronos",
        "KRONOS_DASHBOARD_URL": "http://127.0.0.1:7070"
      }
    }
  }
}
```

Install the skill for Claude Code:

```sh
# Project-level skill
mkdir -p .claude/skills
cp -r .opencode/skills/kronos .claude/skills/kronos

# Or user-level skill
mkdir -p ~/.claude/skills
cp -r .opencode/skills/kronos ~/.claude/skills/kronos
```

Verify with `/mcp` and `/skills` in Claude Code (or `claude mcp list`). The
skill file is `.claude/skills/kronos/SKILL.md`.

### 3. Claude apps / Claude.ai — remote MCP + skill upload

Cloud Claude cannot reach `127.0.0.1`. Expose the MCP endpoint through HTTPS:

```sh
export KRONOS_MCP_TOKEN="$(openssl rand -hex 32)"
KRONOS_MCP_TOKEN="$KRONOS_MCP_TOKEN" \
  ./.venv/bin/python -m webui.research_mcp --transport streamable-http
# listens on http://127.0.0.1:7071/mcp

# In another terminal, start an HTTPS tunnel to 7071
cloudflared tunnel --url http://127.0.0.1:7071
# or: ngrok http 7071
```

The public MCP URL is `https://<tunnel-host>/mcp`.

1. In Claude settings, open **Connectors** → **Add custom connector**.
2. Set the URL to `https://<tunnel-host>/mcp`.
3. Configure authentication:
   - If custom headers are supported, add
     `Authorization: Bearer <KRONOS_MCP_TOKEN>`.
   - If only OAuth is offered, put an authenticating proxy in front of the MCP
     server that validates the token (or use Claude Code / Desktop locally).
4. Enable the connector in the conversation.
5. Upload the skill:
   - Zip the skill folder:
     ```sh
     cd .opencode/skills && zip -r /tmp/kronos-skill.zip kronos
     ```
   - In Claude settings, open **Capabilities / Skills** (name and availability
     depend on your plan and workspace admin) and upload `kronos-skill.zip`.
   - Alternatively paste `SKILL.md` into project instructions if skill upload
     is unavailable.

### Claude remote MCP from Claude Code

```sh
claude mcp add --transport http kronos \
  https://<tunnel-host>/mcp \
  --header "Authorization: Bearer $KRONOS_MCP_TOKEN"
```

---

## ChatGPT setup

ChatGPT web cannot start a local stdio process. Use one of the options below.
The MCP connector option is recommended because the MCP server keeps the REST
API loopback-only and enforces the bearer token.

### Option A — MCP connector (recommended)

1. Start the dashboard and the authenticated MCP HTTP endpoint:

   ```sh
   make up
   export KRONOS_MCP_TOKEN="$(openssl rand -hex 32)"
   KRONOS_MCP_TOKEN="$KRONOS_MCP_TOKEN" \
     ./.venv/bin/python -m webui.research_mcp --transport streamable-http
   ```

2. Expose only port 7071 over HTTPS:

   ```sh
   cloudflared tunnel --url http://127.0.0.1:7071
   # or: ngrok http 7071
   ```

3. In ChatGPT, enable developer mode / custom connectors if your plan offers
   it: **Settings → Apps & Connectors → Advanced settings → Developer mode**
   (labels vary by plan and workspace).
4. Create a connector:
   - Name: `Kronos`
   - URL: `https://<tunnel-host>/mcp`
   - Authentication: bearer token / API key using `KRONOS_MCP_TOKEN`.
     If your workspace only offers OAuth, front the MCP endpoint with an
     authenticating proxy that validates the bearer token.
5. In a chat, enable the Kronos connector/tools and ask:

```text
Check AAPL history for September 2025 with the demo source, then queue a
replay forecast for cutoff 2025-09-30 with kronos-mini, horizon 5, and report
the source, cutoff, predicted close, signal, and MAE versus baseline.
```

### Option B — Custom GPT Action using the REST OpenAPI spec

Use this if your workspace does not offer MCP connectors but supports Custom
GPT Actions.

Because the Flask app rejects non-local `Host` headers, the public proxy must
rewrite `Host` to `127.0.0.1:7070`.

```sh
# Example with ngrok host rewrite
ngrok http 7070 --host-header=rewrite
```

Or put nginx in front:

```nginx
location /api/research/ {
    proxy_pass http://127.0.0.1:7070;
    proxy_set_header Host 127.0.0.1:7070;
    # Add auth here before exposing publicly.
}
```

Then:

1. In ChatGPT, create or edit a **Custom GPT** → **Configure** → **Actions**.
2. Import the schema from:
   `https://<public-host>/api/research/openapi.json`
   (or paste the JSON from `http://127.0.0.1:7070/api/research/openapi.json`).
3. Configure authentication at the proxy (the Flask API itself is unauthenticated).
4. Add the skill instructions from `.opencode/skills/kronos/SKILL.md` to the
   GPT instructions, or attach it as a knowledge file.
5. Test with the same AAPL replay prompt above.

### Option C — Skill-only (no connector)

If connectors/actions are unavailable, use the skill as written guidance:

1. Create a ChatGPT **Project** or **Custom GPT**.
2. Paste the key sections of `.opencode/skills/kronos/SKILL.md` into the
   instructions (data-source rules, workflow, reporting requirements).
3. Attach `SKILL.md` as project knowledge.
4. Note that without a connector/Action, ChatGPT cannot call the local API; it
   can only help write requests and interpret results you paste back.

### OpenAI Codex CLI (optional)

If you use OpenAI Codex locally, add to `~/.codex/config.toml`:

```toml
[mcp_servers.kronos]
command = "/path/to/Kronos/.venv/bin/python"
args = ["-m", "webui.research_mcp"]
env = { PYTHONPATH = "/path/to/Kronos", KRONOS_DASHBOARD_URL = "http://127.0.0.1:7070" }
```

Add the skill content to `AGENTS.md` or your Codex skill/instruction directory
so the agent knows the workflow and reporting rules.

---

## Skill contents at a glance

The skill (`.opencode/skills/kronos/SKILL.md`) covers:

- local setup and container commands;
- data sources (`demo`, `alpaca`, `csv`) and the 32-bar minimum;
- model context limits and Monte Carlo `sample_count`;
- REST endpoints and example payloads;
- all 16 MCP tools and OpenCode config;
- a step-by-step agent workflow (check availability → queue → poll → report);
- troubleshooting.

## Verify everything works

```sh
# Dashboard REST API
curl -s http://127.0.0.1:7070/api/research/health
curl -s http://127.0.0.1:7070/api/research/openapi.json | head -c 200

# Local MCP over stdio (run manually to see it start)
./.venv/bin/python -m webui.research_mcp

# Authenticated MCP over HTTP
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:7071/mcp
# 401 without a token is expected
```

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `403 Forecast Anything WebUI is available on the local machine` | Call REST via `localhost`/`127.0.0.1`, or tunnel the MCP endpoint instead of REST. If using a REST Action, rewrite `Host` to `127.0.0.1:7070`. |
| MCP tool says it cannot reach the local API | Start the dashboard (`make up`) and set `KRONOS_DASHBOARD_URL` for the MCP process. |
| Claude Desktop shows no `kronos` tools | Use absolute paths, set `PYTHONPATH`, and fully restart Claude Desktop. |
| ChatGPT connector cannot connect | Confirm the tunnel URL ends in `/mcp`, is HTTPS, and the token header matches `KRONOS_MCP_TOKEN`. |
| MCP HTTP returns 401 | Send `Authorization: Bearer <KRONOS_MCP_TOKEN>`; unset token means no auth, which is unsafe on a tunnel. |
| Forecast fails with "Found N of M input bars" | Use `check_forecast_availability`, a later cutoff, a shorter interval, or `allow_short_lookback`. |
| TimesFM/Chronos unavailable | Install optional runtimes with `make setup-timesfm` / `make setup-chronos` (or rebuild the container with the matching build arg). |
| Model download is slow on first call | Checkpoints are fetched from Hugging Face once and cached under `webui/.research` or `/data/huggingface` in the container. |
