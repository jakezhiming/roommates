"""Real Docker (and uv) runs: test-pg against a real Postgres container, then pg-mcp serving it
over HTTP in restricted mode. Skipped when Docker isn't reachable, or with
ROOMMATES_SKIP_DOCKER=1. One container for the whole module, removed at the end.

Set ROOMMATES_TEST_PG_IMAGE to use an image you already have (default: test-pg's default).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

import pytest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugins", "roommates-dev", "bin")


def docker_ok() -> bool:
    if os.environ.get("ROOMMATES_SKIP_DOCKER") or not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not docker_ok(), reason="Docker not reachable (or ROOMMATES_SKIP_DOCKER set)")


def cli(env: dict, name: str, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, os.path.join(BIN, name), *args], env=env, capture_output=True, text=True, timeout=timeout, cwd=env.tmp
    )


def psql(container: str, sql: str) -> str:
    return subprocess.run(
        ["docker", "exec", container, "psql", "-qtAX", "-U", "postgres", "-d", "test", "-c", sql],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture(scope="module")
def real_pg(tmp_path_factory, h):
    env = h.make_env(tmp_path_factory.mktemp("integration"))
    image = os.environ.get("ROOMMATES_TEST_PG_IMAGE", "")
    env.config(("[dev.test_pg]\n" + (f'image = "{image}"\n' if image else "")) + "max_age_hours = 1000\n")
    name = f"pytest-{os.getpid()}"
    container = "roommates-test-pg-" + name
    try:
        migrate = f"docker exec {container} psql -q -U postgres -d test -c 'CREATE TABLE IF NOT EXISTS items(id int)'"
        r = cli(env, "test-pg", "start", "--name", name, "--migrate", migrate)
        assert r.returncode == 0, r.stderr
        dsn = r.stdout.strip().splitlines()[-1].split("=", 1)[1]
        yield env, name, container, dsn
    finally:
        cli(env, "test-pg", "stop", "--name", name)
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)


def test_test_pg_real_container(real_pg):
    env, name, container, dsn = real_pg
    assert dsn.startswith("postgresql://postgres:postgres@127.0.0.1:") and dsn.endswith("/test")
    port = dsn.rsplit(":", 1)[1].split("/")[0]
    mounts = subprocess.run(["docker", "exec", container, "cat", "/proc/mounts"], capture_output=True, text=True).stdout
    # The data directory sits on tmpfs: .../data on postgres <= 17 images, .../18/docker on 18+.
    data_dir = psql(container, "SHOW data_directory")
    under = [line.split() for line in mounts.splitlines() if (data_dir + "/").startswith(line.split()[1].rstrip("/") + "/")]
    assert max(under, key=lambda m: len(m[1]))[2] == "tmpfs", (data_dir, under)
    fmt = '{{.HostConfig.Memory}} {{index .Config.Labels "roommates.test-pg"}}'
    assert subprocess.run(["docker", "inspect", "-f", fmt, container], capture_output=True, text=True).stdout.split() == [str(2**30), "1"]
    assert subprocess.run(["docker", "port", container, "5432/tcp"], capture_output=True, text=True).stdout.split() == [f"127.0.0.1:{port}"]
    assert psql(container, "SELECT count(*) FROM items") == "0"  # the migration ran
    assert psql(container, "SHOW max_wal_size") == "128MB"  # the WAL shares the memory cap
    # The container's cgroup is readable, and nothing has been killed for memory.
    rows = json.loads(cli(env, "test-pg", "ls", "--json").stdout)
    assert [(r["oom_kills"], r["oom_killed"], r["memory"]) for r in rows if r["name"] == container] == [(0, False, "1g")]

    psql(container, "INSERT INTO items VALUES (1), (2)")
    again = cli(env, "test-pg", "start", "--name", name)
    assert again.returncode == 0 and "reusing it" in again.stderr
    assert again.stdout.strip().splitlines()[-1] == f"DSN={dsn}"
    assert psql(container, "SELECT count(*) FROM items") == "2"  # same database, data kept
    assert cli(env, "test-pg", "dsn", "--name", name).stdout.strip() == dsn
    rows = json.loads(cli(env, "test-pg", "ls", "--json").stdout)
    assert [r["name"] for r in rows if r["name"] == container] == [container]


def mcp_post(port: int, body: dict, host: str | None = None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json, text/event-stream")
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def run_sql(port: int, sql: str) -> str:
    status, body = mcp_post(
        port, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "execute_sql", "arguments": {"sql": sql}}}
    )
    assert status == 200, body
    return body["result"]["content"][0]["text"]


@pytest.mark.skipif(not shutil.which("uv"), reason="uv not installed")
def test_pg_mcp_serves_restricted_http(real_pg, h, tmp_path):
    env, _name, container, dsn = real_pg
    env = type(env)(env)
    env.tmp = str(tmp_path)
    env["UV_TOOL_DIR"] = str(tmp_path / "uv-tools")
    env["UV_TOOL_BIN_DIR"] = str(tmp_path / "uv-bin")
    r = cli(env, "pg-mcp", "install")
    assert r.returncode == 0, r.stdout + r.stderr

    port = h.free_port()
    env.config(f'[[dev.databases]]\nname = "itest"\nport = {port}\nurl_env = "ITEST_URL"\n')
    env.secrets(f"ITEST_URL={dsn}\n")
    log = open(tmp_path / "serve.log", "w+")  # noqa: SIM115
    srv = subprocess.Popen([sys.executable, os.path.join(BIN, "pg-mcp"), "serve", "itest"], env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        assert h.wait_for(lambda: h.port_open(port) or srv.poll() is not None, 60)
        log.seek(0)
        assert srv.poll() is None, log.read()
        status, init = mcp_post(
            port,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
            },
        )
        assert status == 200 and init["result"]["serverInfo"]["name"] == "postgres-mcp"
        psql(container, "TRUNCATE items; INSERT INTO items VALUES (1), (2), (3)")

        assert "'n': 3" in run_sql(port, "SELECT count(*) AS n FROM items")
        assert run_sql(port, "INSERT INTO items VALUES (4)").startswith("Error")
        assert run_sql(port, "EXPLAIN ANALYZE DELETE FROM items").startswith("Error")
        assert "actual time" in run_sql(port, "EXPLAIN ANALYZE SELECT * FROM items")
        assert psql(container, "SELECT count(*) FROM items") == "3"  # nothing was written

        status, body = mcp_post(port, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, host="evil.example.com")
        assert status == 421  # DNS-rebinding guard

        args = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(srv.pid)], capture_output=True, text=True).stdout
        assert "pg_mcp_launcher.py" in args and dsn not in args
    finally:
        srv.terminate()
        try:
            srv.wait(15)
        except subprocess.TimeoutExpired:
            srv.kill()
        log.seek(0)
        output = log.read()
        log.close()
    assert dsn not in output
