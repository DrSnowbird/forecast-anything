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


@pytest.fixture
def research_api(service):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


async def verify_tools(session, base_url):
    await session.initialize()
    tools = await session.list_tools()
    assert {tool.name for tool in tools.tools} == {"get_history", "get_indicators", "start_forecast", "get_run"}
    forecast_tool = next(tool for tool in tools.tools if tool.name == "start_forecast")
    assert forecast_tool.inputSchema["properties"]["model_key"]["enum"] == ["kronos-mini", "kronos-small", "kronos-base"]
    arguments = {"symbol": "AAPL", "start": "2025-09-01", "end": "2025-09-30"}
    history = await session.call_tool("get_history", arguments)
    assert not history.isError, history
    assert history.structuredContent["symbol"] == "AAPL"
    assert len(history.structuredContent["recent_bars"]) == 5
    indicators = await session.call_tool("get_indicators", arguments)
    assert not indicators.isError, indicators
    assert indicators.structuredContent["histogram"] is not None
    missing = await session.call_tool("get_run", {"run_id": "0" * 32})
    assert missing.isError
    async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
        web = (await client.post("/api/research/forecasts", json=REPLAY | {"model_key": "kronos-mini"})).json()
        mcp = await session.call_tool("start_forecast", {
            "symbol": "AAPL", "cutoff": REPLAY["cutoff"], "model_key": "kronos-mini",
        })
        assert not mcp.isError, mcp
        assert mcp.structuredContent["id"] == web["id"]
        for _ in range(100):
            result = await session.call_tool("get_run", {"run_id": web["id"]})
            assert not result.isError
            if result.structuredContent["state"] == "completed":
                break
            await asyncio.sleep(.05)
        assert result.structuredContent["state"] == "completed", result
        assert result.structuredContent["result"]["model"] == "NeoQuasar/Kronos-mini"
        saved = (await client.get(f"/api/research/forecasts/{web['id']}")).json()["result"]
        for key in ("cutoff", "forecast", "score"):
            assert saved[key] == result.structuredContent["result"][key]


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
