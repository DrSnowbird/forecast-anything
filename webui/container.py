"""Container entrypoint for the Forecast Anything WebUI.

``make up`` serves on 127.0.0.1 only. Inside a container the process must bind
all interfaces so Docker can forward the port. The app still restricts browser
requests to localhost/127.0.0.1, so publish the port on the host loopback
(``-p 127.0.0.1:7070:7070``) and open ``http://localhost:7070``.
"""

import os
import sys

from werkzeug.serving import make_server


def main():
    host = os.environ.get("KRONOS_HOST", "0.0.0.0")
    port = int(os.environ.get("KRONOS_PORT", "7070"))
    os.environ.setdefault("KRONOS_DASHBOARD_URL", f"http://127.0.0.1:{port}")

    from webui.app import app

    server = make_server(host, port, app, threaded=True)
    print(f"Forecast Anything WebUI listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        sys.exit(str(error))
