"""browser-mcp: install, the server command and environment, and its failure paths.

Node and npm are played by small scripts, so nothing is downloaded and no server starts."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import stat
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conftest import PLUGIN  # noqa: E402

PIN = "0.0.86"


def script(path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


@pytest.fixture
def toolchain(env, tmp_path):
    """A fake node (reports v22.5.0, records how it was exec'd) with a fake npm beside it."""
    bindir = tmp_path / "nodebin"
    bindir.mkdir()
    record = tmp_path / "node-exec.json"
    dump = f'import json, os, sys; json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, open("{record}", "w"))'
    node = script(bindir / "node", f'if [ "$1" = "--version" ]; then echo v22.5.0; exit 0; fi\nexec {sys.executable} -c \'{dump}\' "$@"\n')
    npm_log = tmp_path / "npm-args.txt"
    script(
        bindir / "npm",
        f'echo "$@" > {npm_log}\n'
        'prefix=""; prev=""; for a in "$@"; do [ "$prev" = "--prefix" ] && prefix="$a"; prev="$a"; done\n'
        '[ -n "$FAKE_NPM_FAIL" ] && exit 1\n'
        'mkdir -p "$prefix/node_modules/@playwright/mcp"\n'
        f'echo \'{{"version": "{PIN}"}}\' > "$prefix/node_modules/@playwright/mcp/package.json"\n',
    )
    mcp_dir = tmp_path / "mcp"
    env.config({"cdp_host": "127.0.0.1", "cdp_port": env.cdp_ports[0], "mcp_port": env.cdp_ports[1], "node": node, "mcp_dir": str(mcp_dir)})
    return {"node": node, "npm_log": npm_log, "record": record, "mcp_dir": mcp_dir}


def installed(mcp_dir, version=PIN):
    d = mcp_dir / "node_modules" / "@playwright" / "mcp"
    d.mkdir(parents=True, exist_ok=True)
    (d / "package.json").write_text(json.dumps({"version": version}))


@contextlib.contextmanager
def listening(host: str, port: int):
    """A server on host:port that accepts and closes every connection, like a real one. (A bare
    listen() that never accepts fills its queue: macOS then refuses further connections, so a
    second probe from another process reads the port as free.)"""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family) as s:
        s.bind((host, port))
        s.listen(16)
        s.settimeout(0.1)
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                try:
                    conn, _ = s.accept()
                    conn.close()
                except OSError:
                    continue

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            yield
        finally:
            stop.set()
            t.join(2)


def test_help(env):
    r = env.run("browser-mcp", "--help")
    assert r.returncode == 0 and "Exit codes" in r.stdout and "pw:api" in r.stdout


def test_print_shows_the_server_command_and_environment(env, toolchain):
    r = env.run("browser-mcp", "--print", "--", "--console-level", "error")
    assert r.returncode == 0, r.stderr
    env_line, cmd = r.stdout.strip().splitlines()
    assert "DEBUG=pw:api,pw:mcp:error" in env_line and "ROOMMATES_BROWSER_LEASES=" in env_line
    assert cmd.startswith(toolchain["node"] + " " + str(toolchain["mcp_dir"]) + "/node_modules/@playwright/mcp/cli.js --port ")
    for part in (
        f"--port {env.cdp_ports[1]}",
        "--host localhost",
        f"--cdp-endpoint http://127.0.0.1:{env.cdp_ports[0]}",
        "--caps devtools",
        os.path.join(PLUGIN, "browser", "init-page.js"),
    ):
        assert part in cmd
    # The overlay goes in through the init page, into an isolated world, not as a page script.
    assert "--init-script" not in cmd and "overlay.js" not in cmd
    assert cmd.endswith("--console-level error")


def test_dry_run_says_it_would_install(env, toolchain):
    r = env.run("browser-mcp", "--dry-run")
    assert r.returncode == 0
    assert f"would run: {toolchain['node'][:-4]}npm install --prefix {toolchain['mcp_dir']}" in r.stdout
    assert f"@playwright/mcp@{PIN}" in r.stdout
    assert not toolchain["npm_log"].exists()


def test_install_pins_the_version(env, toolchain):
    r = env.run("browser-mcp", "--install")
    assert r.returncode == 0, r.stderr
    args = toolchain["npm_log"].read_text().split()
    assert args[:3] == ["install", "--prefix", str(toolchain["mcp_dir"])] and f"@playwright/mcp@{PIN}" in args and "--save-exact" in args


def test_install_failure(env, toolchain):
    r = env.run("browser-mcp", "--install", env={"FAKE_NPM_FAIL": "1"})
    assert r.returncode == 1 and "npm install failed" in r.stderr


def test_first_run_installs_then_execs_the_server(env, toolchain):
    r = env.run("browser-mcp")
    assert r.returncode == 0, r.stderr
    assert "installing it once" in r.stderr
    rec = json.loads(toolchain["record"].read_text())
    assert rec["argv"][0].endswith("@playwright/mcp/cli.js")
    e = rec["env"]
    assert e["DEBUG"] == "pw:api,pw:mcp:error"
    assert e["ROOMMATES_BROWSER_LEASES"] == os.path.join(env.vars["XDG_STATE_HOME"], "roommates", "browser")
    assert e["ROOMMATES_BROWSER_CDP_URL"] == f"http://127.0.0.1:{env.cdp_ports[0]}"
    assert e["ROOMMATES_BROWSER_LOCK_CLI"] == os.path.join(PLUGIN, "bin", "browser-lock")
    assert e["ROOMMATES_BROWSER_ACTION_TIMEOUT_MS"] == "8000" and e["ROOMMATES_BROWSER_CURSOR"] == "1"
    assert e["PATH"].startswith(os.path.dirname(toolchain["node"]))


def test_no_install_refuses_a_missing_or_wrong_version(env, toolchain):
    r = env.run("browser-mcp", "--no-install")
    assert r.returncode == 1 and "not installed" in r.stderr
    installed(toolchain["mcp_dir"], "0.0.1")
    r = env.run("browser-mcp", "--no-install")
    assert r.returncode == 1 and "browser-mcp --install" in r.stderr


def test_a_taken_port_is_refused(env, toolchain):
    installed(toolchain["mcp_dir"])
    with listening("127.0.0.1", env.cdp_ports[1]):
        r = env.run("browser-mcp")
    assert r.returncode == 1 and f"port {env.cdp_ports[1]} is taken" in r.stderr
    assert not toolchain["record"].exists()


def test_status(env, toolchain):
    r = env.run("browser-mcp", "--status")
    assert r.returncode == 1 and "installed: no" in r.stdout and "not answering" in r.stdout
    installed(toolchain["mcp_dir"])
    with listening("127.0.0.1", env.cdp_ports[1]):
        r = env.run("browser-mcp", "--status")
    assert r.returncode == 0 and f"@playwright/mcp {PIN}" in r.stdout and "answering on" in r.stdout


def test_node_too_old(env, tmp_path):
    bindir = tmp_path / "oldnode"
    bindir.mkdir()
    script(bindir / "node", "echo v18.19.0\n")
    env.config({"mcp_port": env.cdp_ports[1]})
    r = env.run("browser-mcp", "--install", env={"PATH": str(bindir)})
    assert r.returncode == 1 and "Node 22+ is needed, found 18.19.0" in r.stderr


def ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


@pytest.mark.skipif(not ipv6_loopback(), reason="no IPv6 loopback here")
def test_a_server_listening_only_on_ipv6_loopback_counts(env, toolchain):
    # A server bound to `localhost` listens on ::1 alone where localhost resolves to ::1 first.
    import browserlib as bl

    installed(toolchain["mcp_dir"])
    with listening("::1", env.cdp_ports[1]):
        assert bl.port_answers("localhost", env.cdp_ports[1])
        r = env.run("browser-mcp")
        assert r.returncode == 1 and "is taken" in r.stderr
        assert "answering on" in env.run("browser-mcp", "--status").stdout
    assert not bl.port_answers("localhost", env.cdp_ports[1])


def test_cdp_url_brackets_ipv6_hosts():
    import browserlib as bl

    assert bl.cdp_url(dict(bl.DEFAULTS)) == "http://127.0.0.1:9222"
    assert bl.cdp_url(dict(bl.DEFAULTS, cdp_host="::1")) == "http://[::1]:9222"
