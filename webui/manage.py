"""Manage the local WebUI started by the repository Makefile."""

import argparse
import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = Path(os.environ.get("KRONOS_RUN_DIR", ROOT / ".webui-run"))
PID_FILE = RUN_DIR / "server.json"
LOG_FILE = RUN_DIR / "webui.log"


def read_server():
    try:
        server = json.loads(PID_FILE.read_text())
    except FileNotFoundError:
        return None
    if (
        not isinstance(server, dict)
        or type(server.get("pid")) is not int or server["pid"] <= 1
        or type(server.get("port")) is not int
        or not isinstance(server.get("token"), str) or len(server["token"]) != 32
        or any(char not in "0123456789abcdef" for char in server["token"])
    ):
        raise ValueError(f"Invalid process record in {PID_FILE}.")
    return server


def owns_process(server):
    output = subprocess.run(
        ["ps", "-ww", "-p", str(server["pid"]), "-o", "stat=", "-o", "command="],
        capture_output=True, text=True, check=False,
    ).stdout.split(maxsplit=1)
    if len(output) != 2 or output[0].startswith("Z"):
        return False
    marker = f" -m webui.manage serve {server['port']} {server['token']} "
    return marker in output[1]


def up(port):
    server = read_server()
    if server and owns_process(server):
        print(f"Forecast Anything WebUI is already running at http://127.0.0.1:{server['port']}")
        return
    token = uuid4().hex
    read_fd, write_fd = os.pipe()
    try:
        try:
            with LOG_FILE.open("ab") as log:
                process = subprocess.Popen(
                    [sys.executable, "-m", "webui.manage", "serve", str(port), token, str(write_fd)],
                    cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True, pass_fds=(write_fd,),
                )
        finally:
            os.close(write_fd)
        try:
            ready, _, _ = select.select([read_fd], [], [], 30)
            if not ready or os.read(read_fd, 1) != b"1" or process.poll() is not None:
                raise RuntimeError(f"Forecast Anything WebUI could not start. Run 'make logs' or check {LOG_FILE}.")
            server = {"pid": process.pid, "port": port, "token": token}
            temporary = PID_FILE.with_suffix(".tmp")
            temporary.write_text(json.dumps(server))
            temporary.replace(PID_FILE)
        except BaseException:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            raise
    finally:
        os.close(read_fd)
    print(f"Forecast Anything WebUI is running at http://127.0.0.1:{port}")


def down():
    server = read_server()
    if server and owns_process(server):
        try:
            os.kill(server["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(50):
            if not owns_process(server):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("Forecast Anything WebUI is still shutting down. Try 'make down' again shortly.")
        print("Forecast Anything WebUI stopped.")
    else:
        print("Forecast Anything WebUI is already stopped.")
    PID_FILE.unlink(missing_ok=True)


def serve(port, ready_fd):
    from werkzeug.serving import make_server

    os.environ.setdefault("KRONOS_DASHBOARD_URL", f"http://127.0.0.1:{port}")
    from webui.app import app

    with make_server("127.0.0.1", port, app, threaded=True) as server:
        print(f"Forecast Anything WebUI listening at http://127.0.0.1:{port}", flush=True)
        os.write(ready_fd, b"1")
        os.close(ready_fd)
        server.serve_forever()


def main():
    # The internal entry point keeps the ownership token in the process command line.
    if len(sys.argv) == 5 and sys.argv[1] == "serve":
        serve(int(sys.argv[2]), int(sys.argv[4]))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("up", "down", "logs"))
    parser.add_argument("port", type=int)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("PORT must be between 1 and 65535")
    if args.command == "logs":
        if not LOG_FILE.is_file():
            print("No WebUI log yet. Start the server with 'make up'.")
            return
        os.execlp("tail", "tail", "-n", "100", "-f", str(LOG_FILE))
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    with (RUN_DIR / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == "up":
            up(args.port)
        else:
            down()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
