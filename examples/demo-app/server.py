#!/usr/bin/env python3
"""Demo Shop: a small local web app for roommates demos, screenshots and browser tests.

  python3 server.py               serve on 127.0.0.1:8765 (or $PORT)
  python3 server.py --port 0      pick a free port; the URL is printed on the first line
  python3 server.py --log         also log every request to stderr

Pages: /, /product?id=N, /cart, /checkout, /reports. API: POST /api/order,
GET /api/report-rows?offset=N&limit=N, GET /healthz. Everything is served from this folder;
the app makes no requests to anything but this server.

Exit codes: 0 stopped with Ctrl-C or SIGTERM, 1 could not bind the port, 2 usage error.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import random
import signal
import sys
import threading
import time
from datetime import date, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.realpath(__file__))
STATIC = os.path.join(HERE, "static")
DEFAULT_PORT = 8765
REPORT_ROWS = 50
MAX_DELAY = 5.0

STORES = ["Harbour Street", "Market Square", "Riverside", "Old Town", "Station Road", "Hillside", "Mill Lane", "Park View"]
_order_ids = itertools.count(100231)
_order_lock = threading.Lock()


def report_rows() -> list[dict]:
    """The same 50 rows every run, so screenshots and tests are stable."""
    rng = random.Random(7)
    start = date(2026, 11, 2)
    rows = []
    for i in range(REPORT_ROWS):
        orders = rng.randint(18, 140)
        units = orders + rng.randint(4, orders)
        rows.append(
            {
                "date": (start + timedelta(days=i // 2)).isoformat(),
                "store": STORES[(i * 3 + i // 4) % len(STORES)],
                "orders": orders,
                "units": units,
                "revenue": round(orders * rng.uniform(21.0, 58.0), 2),
                "returns": rng.randint(0, max(1, orders // 15)),
            }
        )
    return rows


ROWS = report_rows()


def _int(qs: dict, key: str, default: int) -> int:
    try:
        return int(qs.get(key, [default])[0])
    except (TypeError, ValueError):
        return default


def _delay(qs: dict, default: float) -> float:
    """A ?delay=seconds override (tests use 0), capped so nothing hangs."""
    try:
        value = float(qs["delay"][0]) if "delay" in qs else default
    except ValueError:
        value = default
    return min(max(value, 0.0), MAX_DELAY)


class Handler(SimpleHTTPRequestHandler):
    server_version = "DemoShop/1.0"
    log_requests = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC, **kwargs)

    def log_message(self, format, *args):
        if self.log_requests:
            super().log_message(format, *args)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, status: int, body: object) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        qs = parse_qs(url.query)
        if url.path == "/healthz":
            data = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path == "/api/report-rows":
            offset = max(0, _int(qs, "offset", 0))
            limit = max(0, min(_int(qs, "limit", REPORT_ROWS), REPORT_ROWS))
            # Bigger pages take longer, like a real report query: 4 rows ~0.37 s, 46 rows ~1.1 s.
            time.sleep(_delay(qs, 0.3 + 0.017 * limit))
            self.send_json(200, {"rows": ROWS[offset : offset + limit], "total": len(ROWS), "offset": offset})
            return
        if url.path.startswith("/api/"):
            self.send_json(404, {"error": "not found"})
            return
        # Clean URLs: /cart serves cart.html, /product?id=3 serves product.html.
        page = url.path.rstrip("/")
        if page and "." not in os.path.basename(page) and os.path.isfile(os.path.join(STATIC, page.lstrip("/") + ".html")):
            self.path = page + ".html" + (f"?{url.query}" if url.query else "")
        super().do_GET()

    def do_POST(self):
        url = urlsplit(self.path)
        if url.path != "/api/order":
            self.send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            order = json.loads(self.rfile.read(min(length, 65536)) or b"{}")
            items = order.get("items") if isinstance(order, dict) else None
            count = sum(int(i["qty"]) for i in items) if isinstance(items, list) else 0
        except (ValueError, TypeError, KeyError):
            self.send_json(400, {"error": "order is not valid JSON with items: [{id, qty}]"})
            return
        if count <= 0:
            self.send_json(400, {"error": "the order has no items"})
            return
        time.sleep(_delay(parse_qs(url.query), 0.6))
        with _order_lock:
            order_id = f"DS-{next(_order_ids)}"
        self.send_json(200, {"order_id": order_id, "items": count})


def main(argv: list[str] | None = None) -> int:
    summary, _, details = __doc__.partition("\n\n")
    fmt = argparse.RawDescriptionHelpFormatter
    ap = argparse.ArgumentParser(prog="server.py", description=summary, epilog=details, formatter_class=fmt)
    ap.add_argument("--port", type=int, default=None, help=f"port to listen on (default: $PORT, else {DEFAULT_PORT}; 0 picks a free one)")
    ap.add_argument("--log", action="store_true", help="log every request to stderr")
    args = ap.parse_args(argv)
    port = args.port
    if port is None:
        try:
            port = int(os.environ.get("PORT") or DEFAULT_PORT)
        except ValueError:
            ap.error(f"PORT is not a number: {os.environ['PORT']!r}")
    Handler.log_requests = args.log
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        print(f"server.py: cannot listen on 127.0.0.1:{port}: {e.strerror or e}", file=sys.stderr)
        return 1
    httpd.daemon_threads = True
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=httpd.shutdown, daemon=True).start())
    print(f"Demo Shop running at http://127.0.0.1:{httpd.server_address[1]}/", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
