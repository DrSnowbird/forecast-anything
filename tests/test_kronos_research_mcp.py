import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from werkzeug.serving import make_server

from webui.app import app
from webui.research_mcp import BearerAuth, ResearchClient, create_server
from test_kronos_research import REPLAY, service


ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TOOLS = {
    "get_config", "list_models", "search_symbols", "get_history", "get_indicators",
    "get_history_range", "check_forecast_availability", "start_forecast", "list_forecasts",
    "get_run", "start_comparison", "start_backtest", "list_jobs", "get_job", "cancel_job",
    "retry_comparison",
}


@pytest.fixture
def research_api(service):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


async def poll(session, tool_name, arguments):
    for _ in range(120):
        result = await session.call_tool(tool_name, arguments)
        assert not result.isError, result
        if result.structuredContent["state"] not in ("queued", "running"):
            return result
        await asyncio.sleep(.05)
    raise AssertionError("job did not finish")


async def verify_tools(session, base_url):
    await session.initialize()
    tools = await session.list_tools()
    assert {tool.name for tool in tools.tools} == EXPECTED_TOOLS
    forecast_tool = next(tool for tool in tools.tools if tool.name == "start_forecast")
    assert "pattern" in forecast_tool.inputSchema["properties"]["model_key"]

    config = await session.call_tool("get_config", {})
    assert not config.isError and config.structuredContent["default_model"] == "timesfm-3.0"
    models = await session.call_tool("list_models", {})
    assert not models.isError
    assert "kronos-small" in models.structuredContent["models"]
    assert isinstance(models.structuredContent["tuned_registry"], list)
    symbols = await session.call_tool("search_symbols", {"query": "aapl"})
    assert not symbols.isError and symbols.structuredContent["symbols"][0]["symbol"] == "AAPL"

    arguments = {"symbol": "AAPL", "start": "2025-09-01", "end": "2025-09-30"}
    history = await session.call_tool("get_history", arguments)
    assert not history.isError, history
    assert history.structuredContent["symbol"] == "AAPL"
    assert len(history.structuredContent["recent_bars"]) == 5
    indicators = await session.call_tool("get_indicators", arguments)
    assert not indicators.isError, indicators
    assert indicators.structuredContent["histogram"] is not None
    history_range = await session.call_tool("get_history_range", {
        "interval": "1d", "end": "2025-09-30", "source": "demo", "total_intervals": 100,
    })
    assert not history_range.isError and "start" in history_range.structuredContent
    availability = await session.call_tool("check_forecast_availability", {
        "symbol": "AAPL", "cutoff": REPLAY["cutoff"], "source": "demo",
    })
    assert not availability.isError
    assert availability.structuredContent["minimum_bars"] == 32
    assert availability.structuredContent["available_bars"] >= 32

    missing = await session.call_tool("get_run", {"run_id": "0" * 32})
    assert missing.isError
    async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
        web = (await client.post("/api/research/forecasts", json=REPLAY | {"model_key": "kronos-small"})).json()
        mcp = await session.call_tool("start_forecast", {
            "symbol": "AAPL", "cutoff": REPLAY["cutoff"], "model_key": "kronos-small",
        })
        assert not mcp.isError, mcp
        assert mcp.structuredContent["id"] == web["id"]
        result = await poll(session, "get_run", {"run_id": web["id"]})
        assert result.structuredContent["state"] == "completed", result
        assert result.structuredContent["result"]["model"] == "NeoQuasar/Kronos-small"
        assert "history" not in result.structuredContent["result"]
        saved = (await client.get(f"/api/research/forecasts/{web['id']}")).json()["result"]
        for key in ("cutoff", "forecast", "score"):
            assert saved[key] == result.structuredContent["result"][key]

    forecasts = await session.call_tool("list_forecasts", {})
    assert not forecasts.isError and forecasts.structuredContent["runs"][0]["id"] == web["id"]

    comparison = await session.call_tool("start_comparison", {
        "symbol": "AAPL", "cutoff": REPLAY["cutoff"], "source": "demo",
        "model_keys": ["kronos-small", "kronos-base"],
    })
    assert not comparison.isError, comparison
    comparison_id = comparison.structuredContent["id"]
    completed = await poll(session, "get_job", {"job_id": comparison_id})
    assert completed.structuredContent["kind"] == "comparison"
    assert completed.structuredContent["state"] == "completed"
    assert [item["state"] for item in completed.structuredContent["result"]["models"]] == ["completed", "completed"]
    assert all("history" not in item["result"] for item in completed.structuredContent["result"]["models"])

    jobs = await session.call_tool("list_jobs", {"kind": "comparison"})
    assert not jobs.isError and jobs.structuredContent["jobs"][0]["id"] == comparison_id
    cancelled = await session.call_tool("cancel_job", {"job_id": comparison_id})
    assert not cancelled.isError and cancelled.structuredContent["state"] == "completed"
    retry = await session.call_tool("retry_comparison", {"job_id": comparison_id})
    assert retry.isError

    backtest = await session.call_tool("start_backtest", {
        "symbol": "AAPL", "source": "demo", "model_keys": ["kronos-small"],
        "start": "2025-09-01", "end": "2025-09-15", "lookback": 32, "horizon": 3, "stride": 20,
    })
    assert not backtest.isError, backtest
    backtest_id = backtest.structuredContent["id"]
    backtest_result = await poll(session, "get_job", {"job_id": backtest_id})
    assert backtest_result.structuredContent["kind"] == "backtest"
    assert backtest_result.structuredContent["state"] == "completed"
    model = backtest_result.structuredContent["result"]["models"][0]
    assert model["metrics"] and "predictions" not in model and "signals" not in model
    detailed = await session.call_tool("get_job", {"job_id": backtest_id, "include_predictions": True})
    assert not detailed.isError
    assert detailed.structuredContent["result"]["models"][0]["predictions"]


def test_stdio_replay_shares_web_run(research_api):
    async def test():
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "webui.research_mcp"], cwd=ROOT,
            env={**os.environ, "KRONOS_DASHBOARD_URL": research_api},
        )
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
            await verify_tools(session, research_api)

    asyncio.run(test())


def test_authenticated_streamable_http(research_api):
    token = "fixture-token"
    server = create_server(client=ResearchClient(research_api))
    application = BearerAuth(server.streamable_http_app(), token)
    listener = uvicorn.Config(application, host="127.0.0.1", port=0, log_level="error")
    process = uvicorn.Server(listener)
    thread = threading.Thread(target=process.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if process.started:
                break
            time.sleep(.025)
        assert process.started, "MCP HTTP listener failed to start"
        port = process.servers[0].sockets[0].getsockname()[1]
        url = f"http://127.0.0.1:{port}/mcp"
        assert httpx.get(url, trust_env=False).status_code == 401

        async def test():
            async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, trust_env=False) as client:
                async with streamable_http_client(url, http_client=client) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await verify_tools(session, research_api)

        asyncio.run(test())
    finally:
        process.should_exit = True
        thread.join(timeout=5)
