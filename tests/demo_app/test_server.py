"""Tests for examples/demo-app/server.py: pages, API, port handling and shutdown."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SERVER = os.path.join(ROOT, "examples", "demo-app", "server.py")


def start(tmp_path, *args, env_port=None):
    env = dict(os.environ, HOME=str(tmp_path))
    env.pop("PORT", None)
    if env_port is not None:
        env["PORT"] = env_port
    proc = subprocess.Popen([sys.executable, SERVER, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    line = proc.stdout.readline().strip()
    assert line.startswith("Demo Shop running at http://127.0.0.1:"), (line, proc.stderr.read() if proc.poll() is not None else "")
    return proc, line.rsplit(" ", 1)[1].rstrip("/")


def stop(proc):
    proc.send_signal(signal.SIGTERM)
    try:
        return proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.stderr.close()


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    proc, base = start(tmp_path_factory.mktemp("home"), "--port", "0")
    yield base
    stop(proc)


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as res:
            return res.status, res.headers.get("Content-Type", ""), res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


def post(url, body):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    return get(req)


@pytest.mark.parametrize("path", ["/", "/product?id=3", "/cart", "/checkout", "/reports", "/reports/", "/index.html"])
def test_pages_are_served(server, path):
    status, ctype, body = get(server + path)
    assert status == 200
    assert ctype.startswith("text/html")
    assert b"Demo Shop" in body


def test_assets_and_health(server):
    for path, kind in [("/css/styles.css", "text/css"), ("/js/app.js", "javascript"), ("/favicon.svg", "svg")]:
        status, ctype, _ = get(server + path)
        assert status == 200 and kind in ctype, path
    assert get(server + "/healthz")[2] == b"ok\n"


def test_no_external_urls_in_static_files():
    static = os.path.join(ROOT, "examples", "demo-app", "static")
    for dirpath, _, files in os.walk(static):
        for name in files:
            with open(os.path.join(dirpath, name), encoding="utf-8") as fh:
                text = fh.read().replace("http://www.w3.org/2000/svg", "")
            assert "http://" not in text and "https://" not in text and "//cdn" not in text, name


def test_unknown_paths_404(server):
    assert get(server + "/nope")[0] == 404
    status, ctype, body = get(server + "/api/nope")
    assert status == 404 and "json" in ctype and json.loads(body) == {"error": "not found"}
    assert post(server + "/api/nope", {})[0] == 404


def test_report_rows_page_through_fifty_stable_rows(server):
    status, _, body = get(server + "/api/report-rows?offset=0&limit=4&delay=0")
    first = json.loads(body)
    assert status == 200
    assert first["total"] == 50 and len(first["rows"]) == 4 and first["offset"] == 0
    assert set(first["rows"][0]) == {"date", "store", "orders", "units", "revenue", "returns"}
    rest = json.loads(get(server + "/api/report-rows?offset=4&limit=46&delay=0")[2])
    assert len(rest["rows"]) == 46
    again = json.loads(get(server + "/api/report-rows?offset=0&limit=4&delay=0")[2])
    assert again["rows"] == first["rows"]  # deterministic, so screenshots don't change
    clamped = json.loads(get(server + "/api/report-rows?offset=-3&limit=999&delay=0")[2])
    assert clamped["offset"] == 0 and len(clamped["rows"]) == 50


def test_report_rows_ignore_bad_numbers(server):
    status, _, body = get(server + "/api/report-rows?offset=x&limit=2&delay=0")
    assert status == 200 and len(json.loads(body)["rows"]) == 2


def test_order_returns_increasing_ids(server):
    one = post(server + "/api/order?delay=0", {"items": [{"id": 1, "qty": 2}]})
    two = post(server + "/api/order?delay=0", {"items": [{"id": 3, "qty": 1}]})
    assert one[0] == 200 and two[0] == 200
    a, b = json.loads(one[2]), json.loads(two[2])
    assert a["items"] == 2 and a["order_id"].startswith("DS-")
    assert int(b["order_id"][3:]) == int(a["order_id"][3:]) + 1


@pytest.mark.parametrize("body", [{"items": []}, {}, [], {"items": [{"id": 1}]}, {"items": "x"}, b"not json"])
def test_bad_orders_are_400(server, body):
    status, ctype, data = post(server + "/api/order?delay=0", body)
    assert status == 400 and "json" in ctype
    assert "error" in json.loads(data)


def test_port_from_env(tmp_path):
    proc, base = start(tmp_path, env_port="0")
    try:
        assert get(base + "/healthz")[0] == 200
    finally:
        assert stop(proc) == 0


def test_sigterm_exits_zero(tmp_path):
    proc, _ = start(tmp_path, "--port", "0")
    assert stop(proc) == 0


def test_taken_port_exits_one(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        out = subprocess.run([sys.executable, SERVER, "--port", str(port)], capture_output=True, text=True, timeout=10)
    assert out.returncode == 1
    assert f"cannot listen on 127.0.0.1:{port}" in out.stderr


def test_bad_port_env_is_usage_error(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), PORT="abc")
    out = subprocess.run([sys.executable, SERVER], capture_output=True, text=True, timeout=10, env=env)
    assert out.returncode == 2
    assert "PORT is not a number" in out.stderr


def test_help_mentions_pages_and_exit_codes():
    out = subprocess.run([sys.executable, SERVER, "--help"], capture_output=True, text=True, timeout=10)
    assert out.returncode == 0
    assert "/checkout" in out.stdout and "Exit codes" in out.stdout
