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
    if mode == "exit3":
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

    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
