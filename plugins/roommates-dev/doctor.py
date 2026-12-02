#!/usr/bin/env python3
"""Checks for roommates-dev: one line per check (ok / warn / fail), exit 1 on any fail.

python3 doctor.py
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
sys.dont_write_bytecode = True
import roommates_common as rc  # noqa: E402


def load_cli(name: str):
    """Import a bin/ script (no .py extension) as a module, to reuse its config parsing."""
    path = os.path.join(HERE, "bin", name)
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Report:
    def __init__(self) -> None:
        self.failed = False

    def line(self, level: str, check: str, detail: str) -> None:
        if level == "fail":
            self.failed = True
        print(f"{level} {check}: {detail}")


def check_engine(r: Report, cfg: dict) -> None:
    setting = str(rc.get(cfg, "dev.test_pg.engine", "auto"))
    names = ("docker", "podman") if setting in ("auto", "") else (setting,)
    path = next((rc.which(n) for n in names if rc.which(n)), None)
    if not path:
        r.line("warn", "container engine", f"none of {', '.join(names)} found: test-pg needs one")
        return
    try:
        p = subprocess.run([path, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=3, check=False)
        ok = p.returncode == 0
        detail = p.stdout.strip() or (p.stderr.strip().splitlines() or ["?"])[-1]
    except (OSError, subprocess.TimeoutExpired) as e:
        ok, detail = False, str(e)
    name = os.path.basename(path)
    if ok:
        r.line("ok", "container engine", f"{name} {detail}")
    else:
        r.line("warn", "container engine", f"{name} is installed but its daemon is not reachable ({detail})")


def check_port_tools(r: Report) -> None:
    if os.path.exists("/proc/net/tcp"):
        r.line("ok", "port owners", "/proc/net/tcp")
    elif rc.which("lsof"):
        r.line("ok", "port owners", "lsof")
    else:
        r.line("warn", "port owners", "no /proc/net/tcp and no lsof: dev-server can say a port is taken but not by whom")


def check_config(r: Report, cfg: dict) -> list:
    try:
        dev_server = load_cli("dev-server")
        ports = rc.get(cfg, "dev.watch_ports", dev_server.DEFAULT_WATCH_PORTS)
        if not isinstance(ports, list) or not all(isinstance(p, int) for p in ports):
            r.line("fail", "config dev.watch_ports", "must be a list of port numbers")
        test_pg = load_cli("test-pg")
        test_pg.settings(cfg)
    except SystemExit:
        r.line("fail", "config dev.test_pg", "invalid (run `test-pg ls` for the message)")
    pg_mcp = load_cli("pg-mcp")
    try:
        dbs = pg_mcp.databases(cfg)
    except pg_mcp.ConfigError as e:
        r.line("fail", "config dev.databases", str(e))
        return []
    r.line("ok", "config", f"{len(dbs)} database(s) configured for pg-mcp")
    return dbs


def check_pg_mcp(r: Report, cfg: dict, dbs: list) -> None:
    if not dbs:
        return
    pg_mcp = load_cli("pg-mcp")
    level = "warn"
    if not rc.which("uv"):
        r.line(level, "uv", "not installed: pg-mcp installs postgres-mcp with `uv tool install`")
    py = pg_mcp.tool_python(cfg)
    if os.access(py, os.X_OK):
        r.line("ok", "postgres-mcp", py)
    else:
        r.line(level, "postgres-mcp", "not installed: run `pg-mcp install`")
    path = rc.secrets_path()
    secrets = rc.load_secrets()
    if os.path.exists(path):
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o077:
            r.line("warn", "secrets.env mode", f"{oct(mode)[2:]}: run `chmod 600 {path}`")
        else:
            r.line("ok", "secrets.env mode", "600")
    for d in dbs:
        if secrets.get(d["url_env"]):
            r.line("ok", f"secret {d['url_env']}", f"set (for {d['name']})")
        else:
            r.line("fail", f"secret {d['url_env']}", f"missing from {path} (needed by {d['name']})")
        if pg_mcp.port_open(d["port"]):
            r.line("ok", f"pg-mcp {d['name']}", f"answering on 127.0.0.1:{d['port']}")
        else:
            r.line("warn", f"pg-mcp {d['name']}", f"nothing on 127.0.0.1:{d['port']}: start the service, or `pg-mcp serve {d['name']}`")


def main() -> int:
    r = Report()
    v = sys.version_info
    r.line("ok" if v >= (3, 9) else "fail", "python", f"{v.major}.{v.minor}.{v.micro}")
    try:
        cfg = rc.load_config()
    except rc.TomlError as e:
        r.line("fail", "config", f"{rc.config_path()}: {e}")
        cfg = {}
    check_engine(r, cfg)
    check_port_tools(r)
    dbs = check_config(r, cfg)
    check_pg_mcp(r, cfg, dbs)
    return 1 if r.failed else 0


if __name__ == "__main__":
    sys.exit(main())
