"""pg-mcp: config and secrets handling with a fake interpreter; the real server runs in
test_integration.py."""

from __future__ import annotations

import json
import os
import socket
import sys

import pytest

URL = "postgresql://reader:hunter2-secret@db.example.com:5432/app"


def setup_db(denv, port: int, access: str = "restricted", extra: str = "", python: str = "") -> None:
    cfg = f'[[dev.databases]]\nname = "app-dev"\nport = {port}\nurl_env = "APP_DEV_URL"\naccess = "{access}"\n{extra}'
    if python:
        cfg = f'[dev.pg_mcp]\npython = "{python}"\n\n' + cfg
    denv.config(cfg)


@pytest.fixture
def fake_python(tmp_path):
    """Stands in for postgres-mcp's interpreter: records argv and the relevant env, exits."""
    dump = tmp_path / "server.json"
    script = tmp_path / "fake-python"
    code = (
        "import json,os,sys; json.dump({'argv': sys.argv, 'uri': os.environ.get('DATABASE_URI'), "
        f"'pgoptions': os.environ.get('PGOPTIONS')}}, open({str(dump)!r}, 'w'))"
    )
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" -c "{code}" "$@"\n')
    script.chmod(0o755)
    return script, dump


def test_databases_defaults(load_cli):
    m = load_cli("pg-mcp")
    [d] = m.databases({"dev": {"databases": [{"name": "app-dev", "port": 18520, "url_env": "APP_DEV_URL"}]}})
    assert d == {
        "name": "app-dev",
        "port": 18520,
        "url_env": "APP_DEV_URL",
        "access": "restricted",
        "pool_max": 10,
        "statement_timeout_ms": 30000,
    }
    [u] = m.databases({"dev": {"databases": [{"name": "w", "port": 18521, "url_env": "W", "access": "unrestricted"}]}})
    assert u["statement_timeout_ms"] == 0
    assert m.databases({}) == []


@pytest.mark.parametrize(
    "entries, message",
    [
        ([{"port": 18520, "url_env": "U"}], "name must be"),
        ([{"name": "a b", "port": 18520, "url_env": "U"}], "name must be"),
        ([{"name": "a", "port": 80, "url_env": "U"}], "port must be"),
        ([{"name": "a", "port": "18520", "url_env": "U"}], "port must be"),
        ([{"name": "a", "port": 18520}], "url_env must"),
        ([{"name": "a", "port": 18520, "url_env": "postgres://x"}], "url_env must"),
        ([{"name": "a", "port": 18520, "url_env": "U", "access": "readonly"}], "access must be"),
        ([{"name": "a", "port": 18520, "url_env": "U", "pool_max": 0}], "pool_max"),
        ([{"name": "a", "port": 18520, "url_env": "U"}, {"name": "a", "port": 18521, "url_env": "U"}], "name used twice"),
        ([{"name": "a", "port": 18520, "url_env": "U"}, {"name": "b", "port": 18520, "url_env": "U"}], "port 18520 used twice"),
    ],
)
def test_databases_rejects(load_cli, entries, message):
    m = load_cli("pg-mcp")
    with pytest.raises(m.ConfigError, match=message):
        m.databases({"dev": {"databases": entries}})


def test_serve_passes_url_by_env_never_argv(denv, fake_python, h):
    script, dump = fake_python
    port = h.free_port()
    setup_db(denv, port, python=str(script))
    denv.secrets(f"APP_DEV_URL={URL}\n")
    r = denv.run("pg-mcp", "serve", "app-dev")
    assert r.returncode == 0, r.stderr
    got = json.loads(dump.read_text())
    assert got["uri"] == URL
    assert not any(URL in a or "hunter2" in a for a in got["argv"])
    assert "hunter2" not in r.stdout + r.stderr
    # sys.argv of `python -c` is ['-c', <launcher>, <args>...]
    assert got["argv"][1].endswith("pg_mcp_launcher.py")
    assert got["argv"][2:] == ["--access-mode=restricted", "--http-port", str(port), "--pool-max", "10"]
    assert got["pgoptions"] == "-c default_transaction_read_only=on -c statement_timeout=30000"


def test_serve_unrestricted_has_no_read_only_session(denv, fake_python, h):
    script, dump = fake_python
    setup_db(denv, h.free_port(), access="unrestricted", extra="pool_max = 3\n", python=str(script))
    denv.secrets(f"APP_DEV_URL={URL}\n")
    assert denv.run("pg-mcp", "serve", "app-dev", env={"PGOPTIONS": "-c from_outside=1"}).returncode == 0
    got = json.loads(dump.read_text())
    assert got["pgoptions"] is None
    assert "--access-mode=unrestricted" in got["argv"] and got["argv"][-1] == "3"


def test_serve_dry_run_never_prints_url(denv, h):
    setup_db(denv, h.free_port())
    denv.secrets(f"APP_DEV_URL={URL}\n")
    r = denv.run("pg-mcp", "serve", "app-dev", "--dry-run")
    assert r.returncode == 0
    assert "would run:" in r.stdout and "APP_DEV_URL" in r.stdout and "(not shown)" in r.stdout
    assert "hunter2" not in r.stdout + r.stderr and "example.com" not in r.stdout


def test_serve_failures(denv, fake_python, h, tmp_path):
    script, _ = fake_python
    port = h.free_port()
    setup_db(denv, port, python=str(script))
    r = denv.run("pg-mcp", "serve", "app-dev")
    assert r.returncode == 1 and "APP_DEV_URL is not set in" in r.stderr
    denv.secrets(f"APP_DEV_URL={URL}\n")
    r = denv.run("pg-mcp", "serve", "nope")
    assert r.returncode == 1 and "no database named 'nope'" in r.stderr and "app-dev" in r.stderr
    setup_db(denv, port, python=str(tmp_path / "missing-python"))
    r = denv.run("pg-mcp", "serve", "app-dev")
    assert r.returncode == 1 and "pg-mcp install" in r.stderr
    setup_db(denv, port, python=str(script))
    s = socket.socket()
    s.bind(("127.0.0.1", port))
    s.listen(1)
    try:
        r = denv.run("pg-mcp", "serve", "app-dev")
    finally:
        s.close()
    assert r.returncode == 3 and "already taken" in r.stderr


def test_ls(denv, h):
    assert "no databases configured" in denv.run("pg-mcp", "ls").stdout
    up = socket.socket()
    up.bind(("127.0.0.1", 0))
    up.listen(1)
    port = up.getsockname()[1]
    other = h.free_port()
    denv.config(
        f'[[dev.databases]]\nname = "a"\nport = {port}\nurl_env = "A_URL"\n\n'
        f'[[dev.databases]]\nname = "b"\nport = {other}\nurl_env = "B_URL"\naccess = "unrestricted"\n'
    )
    denv.secrets("A_URL=postgresql://x\n")
    try:
        rows = json.loads(denv.run("pg-mcp", "ls", "--json").stdout)
        text = denv.run("pg-mcp", "ls").stdout
    finally:
        up.close()
    assert [(r["name"], r["up"], r["secret_set"], r["access"]) for r in rows] == [
        ("a", True, True, "restricted"),
        ("b", False, False, "unrestricted"),
    ]
    assert rows[0]["url"] == f"http://127.0.0.1:{port}/mcp"
    assert "B_URL MISSING" in text and "postgresql://x" not in text


def test_add_to_claude_and_install_dry_run(denv, h):
    port = h.free_port()
    setup_db(denv, port)
    r = denv.run("pg-mcp", "add-to-claude", "app-dev")
    assert r.stdout.strip() == f"claude mcp add --transport http --scope user app-dev http://127.0.0.1:{port}/mcp"
    r = denv.run("pg-mcp", "install", "--dry-run")
    assert r.returncode == 0
    assert "uv tool install postgres-mcp==0.3.0 --with mcp==1.30.0 --overrides" in r.stdout
    overrides = r.stdout.split("--overrides", 1)[1].strip()
    assert os.path.isfile(overrides)


def test_bad_config_and_usage(denv):
    denv.config('[[dev.databases]]\nname = "x"\n')
    r = denv.run("pg-mcp", "ls")
    assert r.returncode == 1 and "config:" in r.stderr
    assert denv.run("pg-mcp").returncode == 2
    assert "exit codes" in denv.run("pg-mcp", "--help").stdout


def test_launcher_split_args(load_cli):
    launcher = load_cli("mcp/pg_mcp_launcher.py")
    assert launcher.split_args(["--access-mode=restricted", "--http-port", "18520", "--pool-max", "4"]) == (
        18520,
        4,
        ["--access-mode=restricted"],
    )
    assert launcher.split_args(["--access-mode=unrestricted"]) == (None, None, ["--access-mode=unrestricted"])


def test_service_spec(h):
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugins", "roommates-dev")
    with open(os.path.join(root, "services", "pg-mcp.json")) as fh:
        spec = json.load(fh)
    assert spec["name"] == "roommates-pg-mcp"  # the core adds @<db> (systemd) or .<db> (launchd)
    assert spec["kind"] == "daemon" and spec["instances_from"] == "dev.databases"
    assert spec["command"] == ["pg-mcp", "serve", "{name}"]
    assert os.access(os.path.join(root, "bin", spec["command"][0]), os.X_OK)
