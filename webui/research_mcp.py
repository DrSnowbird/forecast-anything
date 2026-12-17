"""MCP adapter for an already running Kronos research dashboard."""

import argparse
import hmac
import os
from datetime import date
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

from .model_catalog import DEFAULT_MODEL, ModelKey
from .research import Interval, Source


class ResearchClient:
    def __init__(self, base_url=None):
        self.base_url = (base_url or os.environ.get("KRONOS_DASHBOARD_URL", "http://127.0.0.1:7070")).rstrip("/")

    async def request(self, method, path, payload=None):
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=90, trust_env=False) as client:
                options = {"params": payload} if method == "GET" else {"json": payload}
                response = await client.request(method, "/api/research/" + path, **options)
                body = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise ToolError("Could not reach the local Kronos research API. Check that the dashboard is running.") from error
        if not response.is_success:
            raise ToolError(body.get("error", f"Kronos returned HTTP {response.status_code}."))
        return body


def selection(symbol, interval, source, dataset_id):
    arguments = {"symbol": symbol, "interval": interval, "source": source}
    if dataset_id is not None:
        arguments["dataset_id"] = dataset_id
    return arguments


def create_server(client=None, host="127.0.0.1", port=7071):
    api = client or ResearchClient()
    server = FastMCP(
        "Kronos research", host=host, port=port, stateless_http=True, json_response=True,
        instructions="Research US equities. Report the data source and cutoff. Demo prices are synthetic.",
    )

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def get_history(symbol: str, start: date, end: date, interval: Interval = "1d",
                          source: Source = "demo", dataset_id: str | None = None) -> dict[str, Any]:
        """Get date coverage, statistics, and the five latest observed bars."""
        body = await api.request("GET", "history", {
            **selection(symbol, interval, source, dataset_id), "start": start.isoformat(), "end": end.isoformat(),
        })
        body.pop("indicators")
        body["recent_bars"] = body.pop("bars")[-5:]
        return body

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def get_indicators(symbol: str, start: date, end: date, interval: Interval = "1d",
                             source: Source = "demo", dataset_id: str | None = None) -> dict[str, Any]:
        """Get the latest MACD, Bollinger Bands, and volume readings for the chosen dataset."""
        body = await api.request("GET", "history", {
            **selection(symbol, interval, source, dataset_id), "start": start.isoformat(), "end": end.isoformat(),
        })
        return {
            "symbol": body["symbol"], "interval": body["interval"], "source": body["source_label"],
            "timestamp": body["last_bar"], "volume": body["bars"][-1]["volume"],
            **{name: values[-1] for name, values in body["indicators"].items()},
        }

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
    async def start_forecast(symbol: str, cutoff: date | None = None, interval: Interval = "1d",
                             source: Source = "demo", lookback: int = 400, horizon: int = 5,
                             dataset_id: str | None = None, model_key: ModelKey = DEFAULT_MODEL) -> dict[str, Any]:
        """Queue a forecast with Mini, Small, or Base. Supply a cutoff date for historical replay."""
        return minimize_run(await api.request("POST", "forecasts", {
            **selection(symbol, interval, source, dataset_id), "lookback": lookback, "horizon": horizon,
            "mode": "replay" if cutoff else "latest", "cutoff": cutoff.isoformat() if cutoff else None,
            "model_key": model_key,
        }))

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def get_run(run_id: str) -> dict[str, Any]:
        """Get forecast state, scored results, and its dashboard link. A queued or running job is still pending."""
        if len(run_id) != 32 or any(letter not in "0123456789abcdef" for letter in run_id):
            raise ToolError("Enter a Kronos run ID returned by start_forecast.")
        return minimize_run(await api.request("GET", "forecasts/" + run_id))

    return server


def minimize_run(run):
    if run["result"]:
        run["result"].pop("history", None)
    return run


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
