"""MCP adapter for an already running Kronos stock research dashboard."""

import argparse
import hmac
import os
from datetime import date
from typing import Annotated, Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse

from .model_catalog import DEFAULT_MODEL
from .research import Interval, Source


ModelKeyRef = Annotated[
    str,
    Field(pattern=r"^(kronos-(mini|small|base)|chronos-3-(base|small)|timesfm-3\.0|tuned-[a-f0-9]{32})$"),
]
RunId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
JobId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
JobKind = Annotated[str, Field(pattern=r"^(comparison|backtest|finetune)$")]

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True)
WRITE_JOB = ToolAnnotations(readOnlyHint=False, destructiveHint=False)


class ResearchClient:
    def __init__(self, base_url=None):
        self.base_url = (base_url or os.environ.get("KRONOS_DASHBOARD_URL", "http://127.0.0.1:7070")).rstrip("/")

    async def request(self, method, path, payload=None):
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=120, trust_env=False) as client:
                options = {"params": payload} if method == "GET" else {"json": payload}
                response = await client.request(method, "/api/research/" + path, **options)
        except httpx.HTTPError as error:
            raise ToolError("Could not reach the local Kronos research API. Check that the dashboard is running.") from error
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.is_success:
            raise ToolError(body.get("error", f"Kronos returned HTTP {response.status_code}."))
        return body


def selection(symbol, interval, source, dataset_id, adjustment="split"):
    arguments = {"symbol": symbol, "interval": interval, "source": source}
    if adjustment != "split":
        arguments["adjustment"] = adjustment
    if dataset_id is not None:
        arguments["dataset_id"] = dataset_id
    return arguments


def forecast_request(symbol, cutoff, interval, source, lookback, horizon, dataset_id, model_key,
                     adjustment="split", sample_count=1, allow_short_lookback=False,
                     buy_threshold_bps=None, sell_threshold_bps=None):
    payload = {
        **selection(symbol, interval, source, dataset_id, adjustment),
        "lookback": lookback,
        "horizon": horizon,
        "mode": "replay" if cutoff else "latest",
        "model_key": model_key,
    }
    if cutoff is not None:
        payload["cutoff"] = cutoff.isoformat()
    if sample_count != 1:
        payload["sample_count"] = sample_count
    if allow_short_lookback:
        payload["allow_short_lookback"] = True
    if buy_threshold_bps is not None:
        payload["buy_threshold_bps"] = buy_threshold_bps
    if sell_threshold_bps is not None:
        payload["sell_threshold_bps"] = sell_threshold_bps
    return payload


def create_server(client=None, host="127.0.0.1", port=7071):
    api = client or ResearchClient()
    server = FastMCP(
        "Kronos research", host=host, port=port, stateless_http=True, json_response=True,
        instructions=(
            "Research US equities with the local Forecast Anything stock dashboard. "
            "Call get_config or check_forecast_availability before forecasting. "
            "Report the data source and cutoff in every answer. Demo prices are synthetic; "
            "Alpaca data may be delayed. Forecast runs and comparison/backtest jobs are asynchronous: "
            "poll get_run or get_job until the state is completed, failed, or cancelled."
        ),
    )

    @server.tool(annotations=READ_ONLY)
    async def get_config() -> dict[str, Any]:
        """Get dashboard defaults, data sources, intervals, available models, and Alpaca/TimesFM status."""
        return await api.request("GET", "config")

    @server.tool(annotations=READ_ONLY)
    async def list_models() -> dict[str, Any]:
        """List built-in and published models plus the full fine-tuned model registry."""
        config = await api.request("GET", "config")
        registry = await api.request("GET", "models")
        return {
            "default_model": config["default_model"],
            "models": config["models"],
            "tuned_registry": registry,
            "timesfm_status": config["timesfm_status"],
        }

    @server.tool(annotations=READ_ONLY)
    async def search_symbols(query: str = "") -> dict[str, Any]:
        """Search supported demo tickers by symbol or company name."""
        return {"symbols": await api.request("GET", "symbols", {"q": query})}

    @server.tool(annotations=READ_ONLY)
    async def get_history(symbol: str, start: date, end: date, interval: Interval = "1d",
                          source: Source = "demo", dataset_id: str | None = None,
                          adjustment: str = "split") -> dict[str, Any]:
        """Get date coverage, statistics, and the five latest observed bars."""
        body = await api.request("GET", "history", {
            **selection(symbol, interval, source, dataset_id, adjustment),
            "start": start.isoformat(), "end": end.isoformat(),
        })
        body.pop("indicators")
        body["recent_bars"] = body.pop("bars")[-5:]
        return body

    @server.tool(annotations=READ_ONLY)
    async def get_indicators(symbol: str, start: date, end: date, interval: Interval = "1d",
                             source: Source = "demo", dataset_id: str | None = None,
                             adjustment: str = "split") -> dict[str, Any]:
        """Get the latest MACD, Bollinger Bands, and volume readings for the chosen dataset."""
        body = await api.request("GET", "history", {
            **selection(symbol, interval, source, dataset_id, adjustment),
            "start": start.isoformat(), "end": end.isoformat(),
        })
        return {
            "symbol": body["symbol"], "interval": body["interval"], "source": body["source_label"],
            "timestamp": body["last_bar"], "volume": body["bars"][-1]["volume"],
            **{name: values[-1] for name, values in body["indicators"].items()},
        }

    @server.tool(annotations=READ_ONLY)
    async def get_history_range(interval: Interval, end: date, source: Source = "demo",
                                total_intervals: int | None = None) -> dict[str, Any]:
        """Suggest the earliest start date that fits a bar budget for the chosen interval and end date."""
        payload = {"interval": interval, "end": end.isoformat(), "source": source}
        if total_intervals is not None:
            payload["total_intervals"] = total_intervals
        return await api.request("GET", "history-range", payload)

    @server.tool(annotations=READ_ONLY)
    async def check_forecast_availability(symbol: str, cutoff: date | None = None,
                                          interval: Interval = "1d", source: Source = "demo",
                                          lookback: int = 400, horizon: int = 5,
                                          dataset_id: str | None = None, model_key: ModelKeyRef = DEFAULT_MODEL,
                                          adjustment: str = "split") -> dict[str, Any]:
        """Check available input bars and a suggested cutoff without queuing a forecast."""
        return await api.request("POST", "forecasts/availability", forecast_request(
            symbol, cutoff, interval, source, lookback, horizon, dataset_id, model_key,
            adjustment=adjustment,
        ))

    @server.tool(annotations=WRITE_JOB)
    async def start_forecast(symbol: str, cutoff: date | None = None, interval: Interval = "1d",
                             source: Source = "demo", lookback: int = 400, horizon: int = 5,
                             dataset_id: str | None = None, model_key: ModelKeyRef = DEFAULT_MODEL,
                             adjustment: str = "split", sample_count: int = 1,
                             allow_short_lookback: bool = False,
                             buy_threshold_bps: float | None = None,
                             sell_threshold_bps: float | None = None) -> dict[str, Any]:
        """Queue a forecast. Supply cutoff for historical replay; omit it for the latest complete bar.

        Use sample_count > 1 for Monte Carlo p10/p90 bands. model_key accepts built-in checkpoints
        or a published tuned-<32 hex> key.
        """
        payload = forecast_request(
            symbol, cutoff, interval, source, lookback, horizon, dataset_id, model_key,
            adjustment=adjustment, sample_count=sample_count, allow_short_lookback=allow_short_lookback,
            buy_threshold_bps=buy_threshold_bps, sell_threshold_bps=sell_threshold_bps,
        )
        return minimize_run(await api.request("POST", "forecasts", payload))

    @server.tool(annotations=READ_ONLY)
    async def list_forecasts() -> dict[str, Any]:
        """List the twelve most recent forecast runs with their state."""
        return {"runs": await api.request("GET", "forecasts")}

    @server.tool(annotations=READ_ONLY)
    async def get_run(run_id: RunId) -> dict[str, Any]:
        """Get forecast state, scored results, and its dashboard link. Poll until it is no longer queued/running."""
        return minimize_run(await api.request("GET", "forecasts/" + run_id))

    @server.tool(annotations=WRITE_JOB)
    async def start_comparison(symbol: str, model_keys: list[str], cutoff: date | None = None,
                               interval: Interval = "1d", source: Source = "demo", lookback: int = 400,
                               horizon: int = 5, dataset_id: str | None = None,
                               adjustment: str = "split", sample_count: int = 1,
                               allow_short_lookback: bool = False) -> dict[str, Any]:
        """Queue the same forecast across 2-6 models on a shared input snapshot."""
        payload = forecast_request(
            symbol, cutoff, interval, source, lookback, horizon, dataset_id,
            model_keys[0] if model_keys else DEFAULT_MODEL,
            adjustment=adjustment, sample_count=sample_count, allow_short_lookback=allow_short_lookback,
        )
        payload["model_keys"] = model_keys
        return minimize_job(await api.request("POST", "jobs/comparison", payload))

    @server.tool(annotations=WRITE_JOB)
    async def start_backtest(symbol: str, model_keys: list[str], start: date, end: date,
                             interval: Interval = "1d", source: Source = "demo", lookback: int = 64,
                             horizon: int = 5, stride: int = 5, dataset_id: str | None = None,
                             adjustment: str = "split", buy_threshold_bps: float | None = None,
                             sell_threshold_bps: float | None = None,
                             strategy: dict[str, Any] | None = None) -> dict[str, Any]:
        """Queue a walk-forward backtest for one or more models over a historical test range."""
        payload = {
            **selection(symbol, interval, source, dataset_id, adjustment),
            "model_keys": model_keys,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "lookback": lookback,
            "horizon": horizon,
            "stride": stride,
        }
        if buy_threshold_bps is not None:
            payload["buy_threshold_bps"] = buy_threshold_bps
        if sell_threshold_bps is not None:
            payload["sell_threshold_bps"] = sell_threshold_bps
        if strategy is not None:
            payload["strategy"] = strategy
        return minimize_job(await api.request("POST", "jobs/backtest", payload))

    @server.tool(annotations=READ_ONLY)
    async def list_jobs(kind: JobKind | None = None) -> dict[str, Any]:
        """List the fifteen most recent comparison, backtest, or fine-tune jobs."""
        return {"jobs": await api.request("GET", "jobs", {"kind": kind} if kind else None)}

    @server.tool(annotations=READ_ONLY)
    async def get_job(job_id: JobId, include_predictions: bool = False) -> dict[str, Any]:
        """Get job state, progress, and result. Large prediction rows are omitted unless include_predictions is true."""
        return minimize_job(await api.request("GET", "jobs/" + job_id), include_predictions)

    @server.tool(annotations=WRITE_JOB)
    async def cancel_job(job_id: JobId) -> dict[str, Any]:
        """Cancel a queued or running comparison, backtest, or fine-tune job."""
        return minimize_job(await api.request("POST", f"jobs/{job_id}/cancel", {}))

    @server.tool(annotations=WRITE_JOB)
    async def retry_comparison(job_id: JobId) -> dict[str, Any]:
        """Retry only the failed model forecasts of a comparison job on the same inputs."""
        return minimize_job(await api.request("POST", f"jobs/{job_id}/retry", {}))

    return server


def minimize_run(run):
    if run.get("result"):
        run["result"].pop("history", None)
    return run


def minimize_job(job, include_predictions=False):
    result = job.get("result")
    if not result:
        return job
    if job.get("kind") == "comparison":
        for model in result.get("models", []):
            if model.get("result"):
                model["result"].pop("history", None)
    elif job.get("kind") == "backtest" and not include_predictions:
        for model in result.get("models", []):
            model.pop("predictions", None)
            model.pop("signals", None)
            strategy = model.get("strategy")
            if isinstance(strategy, dict):
                strategy.pop("equity", None)
                strategy.pop("benchmark", None)
    return job


class BearerAuth:
    def __init__(self, app, token):
        self.app = app
        self.expected = ("Bearer " + token).encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            authorization = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(authorization, self.expected):
                response = JSONResponse({"error": "Unauthorized"}, 401, {"WWW-Authenticate": "Bearer"})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7071)
    args = parser.parse_args()
    server = create_server(host=args.host, port=args.port)
    if args.transport == "stdio":
        server.run()
        return
    import uvicorn

    token = os.environ.get("KRONOS_MCP_TOKEN")
    if args.host != "127.0.0.1":
        parser.error("Run the private MCP endpoint on 127.0.0.1 and use an authenticated proxy for staging.")
    application = server.streamable_http_app()
    uvicorn.run(BearerAuth(application, token) if token else application, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
