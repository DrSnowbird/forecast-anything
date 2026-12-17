"""Opt-in OpenCode client test. Set KRONOS_TEST_OPENCODE=1 to run it."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from test_kronos_research import REPLAY
from test_kronos_research_mcp import research_api, service


@pytest.mark.skipif(os.environ.get("KRONOS_TEST_OPENCODE") != "1", reason="requires local OpenCode v2")
def test_opencode_reads_the_same_saved_replay(research_api, tmp_path):
    executable = shutil.which("opencode")
    assert executable, "Install OpenCode v2 before running this test"
    repo = Path(__file__).resolve().parents[1]
    with httpx.Client(base_url=research_api, trust_env=False) as api:
        response = api.post("/api/research/forecasts", json=REPLAY)
        response.raise_for_status()
        run_id = response.json()["id"]
        for _ in range(100):
            saved = api.get(f"/api/research/forecasts/{run_id}").json()
            if saved["state"] == "completed":
                break
            time.sleep(.05)
        assert saved["state"] == "completed", saved

    requests = []

    class FixtureModel(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tools = {item["function"]["name"] for item in body.get("tools", []) if "function" in item}
            count = len(requests)
            delta = {"role": "assistant", "content": "Kronos replay check"}
            finish = "stop"
            if "kronos_get_run" in tools:
                requests.append(body)
                if count < 2:
                    name, arguments = (
                        ("kronos_start_forecast", {"symbol": "AAPL", "cutoff": REPLAY["cutoff"]})
                        if count == 0 else ("kronos_get_run", {"run_id": run_id})
                    )
                    delta = {"role": "assistant", "tool_calls": [{
                        "index": 0, "type": "function", "id": f"call_{count}",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }]}
                    finish = "tool_calls"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for item, reason in ((delta, None), ({}, finish)):
                chunk = {"id": f"fixture-{count}", "model": "kronos-test", "object": "chat.completion.chunk",
                         "created": 1700000000, "choices": [{"index": 0, "delta": item, "finish_reason": reason}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureModel)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    project = tmp_path / "project"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    configuration = {
        "model": "fixture/kronos-test",
        "mcp": {"servers": {"kronos": {
            "type": "local", "protocol": "legacy", "codemode": False, "cwd": str(repo),
            "command": [sys.executable, "-m", "webui.research_mcp"],
            "environment": {"KRONOS_DASHBOARD_URL": research_api},
        }}},
        "providers": {"fixture": {
            "name": "Fixture", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{server.server_port}/v1", "apiKey": "local-fixture"},
            "models": {"kronos-test": {
                "modelID": "kronos-test", "name": "Kronos fixture",
                "capabilities": {"tools": True, "input": ["text"], "output": ["text"]},
                "limit": {"context": 32768, "output": 1024},
            }},
        }},
    }
    (project / "opencode.json").write_text(json.dumps(configuration), encoding="utf-8")
    env = {**os.environ, **{
        f"XDG_{key}_HOME": str(tmp_path / key.lower()) for key in ("DATA", "CONFIG", "CACHE", "STATE")
    }}
    for key in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT", "OPENCODE_CONFIG_DIR"):
        env.pop(key, None)

    def cli(*arguments, timeout=10):
        return subprocess.run(
            [executable, *arguments], cwd=project, env=env, capture_output=True, text=True, timeout=timeout,
        )

    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        assert cli("service", "set", "port", str(port)).returncode == 0
        for _ in range(10):
            discovery = cli("mcp", "list")
            if "kronos  connected" in discovery.stdout:
                break
            time.sleep(.5)
        else:
            pytest.fail(discovery.stdout + discovery.stderr)
        result = cli(
            "run", "--archived", "--auto", "--format", "json", "--model", "fixture/kronos-test",
            "Submit the synthetic AAPL replay for 2025-09-30 and read the result.", timeout=25,
        )
        assert result.returncode == 0, result.stderr
        assert len(requests) >= 3, result.stdout
        outputs = []
        for message in requests[-1]["messages"]:
            if message["role"] == "tool":
                try:
                    outputs.append(json.loads(message["content"]))
                except (TypeError, ValueError):
                    continue
        assert len(outputs) >= 2, result.stdout
        assert outputs[-2]["id"] == outputs[-1]["id"] == run_id
        for key in ("cutoff", "forecast", "score"):
            assert outputs[-1]["result"][key] == saved["result"][key]
    finally:
        cli("service", "stop")
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
