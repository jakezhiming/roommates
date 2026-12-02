#!/usr/bin/env python3
"""A stand-in for Chrome in browser-up's tests: answers /json/version on the port from
--remote-debugging-port, and records its argv to $FAKE_CHROME_LOG.

FAKE_CHROME_MODE=exit3 exits at once with code 3; =silent sleeps without listening.
"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer


def main() -> int:
    log = os.environ.get("FAKE_CHROME_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"pid": os.getpid(), "argv": sys.argv[1:]}) + "\n")
    mode = os.environ.get("FAKE_CHROME_MODE", "")
    if mode == "sandbox":
        sys.stderr.write("[1:1:FATAL:zygote_host_impl_linux.cc] No usable sandbox! You are probably running as root.\n")
        sys.exit(1)
    if mode == "exit3":
        sys.stderr.write("fake chrome: simulated crash\n")
        return 3
    if mode == "silent":
        time.sleep(30)
        return 0
    port = next(int(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--remote-debugging-port="))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"Browser": "FakeChrome/1.0", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/browser/fake-id"})
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    class Server(HTTPServer):
        def server_bind(self):
            # HTTPServer.server_bind calls socket.getfqdn(), a reverse DNS lookup that can stall
            # for many seconds on macOS runners. A fake doesn't need a server name.
            self.socket.bind(self.server_address)
            self.server_address = self.socket.getsockname()
            self.server_name, self.server_port = "localhost", self.server_address[1]

    server = Server(("127.0.0.1", port), Handler)
    sys.stderr.write(f"fake chrome: listening on 127.0.0.1:{port}\n")
    sys.stderr.flush()
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
