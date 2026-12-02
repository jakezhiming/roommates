"""Fixtures for the roommates-browser Python tests: temp HOME/XDG dirs, a config, the fake CDP
helper, and a way to run the plugin's CLIs and hooks as subprocesses."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PLUGIN = os.path.join(ROOT, "plugins", "roommates-browser")
BIN = os.path.join(PLUGIN, "bin")
sys.path[:0] = [os.path.join(PLUGIN, "lib"), os.path.join(PLUGIN, "browser")]


def load_cli(name: str):
    """Import an extensionless CLI (bin/browser-up) as a module."""
    path = os.path.join(BIN, name)
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.vars = {
            "HOME": str(self.home),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "CLAUDE_PID": str(os.getpid()),
            "CLAUDE_CODE_SESSION_ID": "abcdef12-3456-7890",
            "ROOMMATES_BROWSER_CDP_HELPER": os.path.join(HERE, "fake_cdp.py"),
            "FAKE_CDP_STATE": str(tmp_path / "cdp.json"),
            "ROOMMATES_PLATFORM": "linux",
            "DISPLAY": ":99",  # a desktop, as far as browser-up's display check knows
        }
        for k in ("ROOMMATES_DISABLE", "ROOMMATES_CONFIG", "CLAUDE_CONFIG_DIR", "ROOMMATES_BROWSER_MCP_PORT"):
            monkeypatch.delenv(k, raising=False)
        for k, v in self.vars.items():
            monkeypatch.setenv(k, v)
        self.cdp_ports = (free_port(), free_port())
        self.config({"cdp_host": "127.0.0.1", "cdp_port": self.cdp_ports[0], "mcp_port": self.cdp_ports[1]})
        self.chrome(pages=[{"target": "H1", "window": 1, "url": "about:blank", "title": "the human's tab"}])

    # --- config and fake Chrome ---------------------------------------------------------------
    def config(self, browser: dict, extra: str = "") -> None:
        d = self.tmp / "config" / "roommates"
        d.mkdir(parents=True, exist_ok=True)
        lines = ["[browser]"] + [f"{k} = {json.dumps(v)}" for k, v in browser.items()]
        (d / "config.toml").write_text("\n".join(lines) + "\n" + extra)

    def chrome(self, **state) -> None:
        st = {"up": True, "browser": "B1", "pages": [], "next": 1}
        st.update(state)
        (self.tmp / "cdp.json").write_text(json.dumps(st))

    def cdp_state(self) -> dict:
        return json.loads((self.tmp / "cdp.json").read_text())

    def update_chrome(self, **changes) -> None:
        st = self.cdp_state()
        st.update(changes)
        (self.tmp / "cdp.json").write_text(json.dumps(st))

    def calls(self, cmd: str | None = None) -> list:
        c = self.cdp_state().get("calls", [])
        return [x for x in c if x and x[0] == cmd] if cmd else c

    # --- leases -------------------------------------------------------------------------------
    @property
    def lease_dir(self):
        return self.tmp / "state" / "roommates" / "browser"

    def lease(self, key: str = "abcdef12") -> dict | None:
        p = self.lease_dir / f"{key}.json"
        return json.loads(p.read_text()) if p.exists() else None

    def write_lease(self, key: str, **fields) -> None:
        self.lease_dir.mkdir(parents=True, exist_ok=True)
        d = {"key": key, "session": key, "pid": os.getpid(), "pid_start": None, "created": time.time(), "updated": time.time()}
        d.update(fields)
        (self.lease_dir / f"{key}.json").write_text(json.dumps(d))

    # --- running things -----------------------------------------------------------------------
    def run(self, cli: str, *args, input: str | None = None, env: dict | None = None, timeout: float = 30) -> subprocess.CompletedProcess:
        full = dict(os.environ)
        full.update(env or {})
        path = cli if os.path.isabs(cli) else os.path.join(BIN, cli)
        return subprocess.run(
            [sys.executable, path, *map(str, args)], input=input, capture_output=True, text=True, env=full, timeout=timeout
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)
