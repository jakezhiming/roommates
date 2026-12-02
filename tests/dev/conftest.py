"""Shared fixtures for the roommates-dev tests.

Every test gets its own HOME and XDG dirs under tmp_path, so nothing touches the real
~/.local/state/roommates or ~/.config/roommates. CLIs run as `sys.executable bin/<name>`, so the
whole suite runs on whichever Python pytest runs on (3.9 included).
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates-dev")
BIN = os.path.join(PLUGIN, "bin")
FAKE_ENGINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_engine.py")
# A test HTTP server that listens at once (stock http.server can stall on macOS; see the file).
TINY_SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tiny_server.py")
SESSION = "sessaaaa1111"
sys.dont_write_bytecode = True


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        return True
    except OSError:
        return False


def wait_for(cond, timeout: float = 10.0, step: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


def pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie still answers kill(0)
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


class Helpers:
    """Plain helpers, handed to tests as the `h` fixture (conftest can't be imported by name
    under --import-mode=importlib)."""

    SESSION = SESSION
    TINY_SERVER = TINY_SERVER
    free_port = staticmethod(free_port)
    port_open = staticmethod(port_open)
    wait_for = staticmethod(wait_for)
    pid_running = staticmethod(pid_running)
    make_env = staticmethod(lambda base: make_env(base))


@pytest.fixture(scope="session")
def h():
    return Helpers


class Env(dict):
    """The environment for CLI subprocesses, plus helpers bound to it."""

    tmp: str

    def run(self, name: str, *args: str, cwd: str | None = None, timeout: float = 60, **extra) -> subprocess.CompletedProcess:
        env = dict(self)
        env.update(extra.pop("env", {}))
        return subprocess.run(
            [sys.executable, os.path.join(BIN, name), *args], env=env, cwd=cwd or self.tmp, capture_output=True, text=True, timeout=timeout
        )

    def config(self, text: str) -> str:
        path = os.path.join(self["XDG_CONFIG_HOME"], "roommates", "config.toml")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def secrets(self, text: str, mode: int = 0o600) -> str:
        path = os.path.join(self["XDG_CONFIG_HOME"], "roommates", "secrets.env")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def state(self, *parts: str) -> str:
        return os.path.join(self["XDG_STATE_HOME"], "roommates", *parts)


def make_env(base) -> Env:
    """An environment with its own HOME and XDG dirs under `base` (a pathlib.Path)."""
    env = Env(os.environ)
    for k in list(env):
        if k.startswith(("CLAUDE", "ROOMMATES_", "UV_TOOL")) or k in ("AI_AGENT",):
            del env[k]
    env.tmp = str(base)
    for k, sub in (("HOME", "home"), ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config")):
        d = base / sub
        d.mkdir()
        env[k] = str(d)
    env["CLAUDE_CODE_SESSION_ID"] = SESSION
    env["CLAUDE_PID"] = str(os.getpid())  # leases owned by this live test process
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


@pytest.fixture
def denv(tmp_path, monkeypatch) -> Env:
    """Isolated HOME/XDG dirs, a fixed session id, and the agent markers dev-server strips."""
    env = make_env(tmp_path)
    for k in [k for k in os.environ if k.startswith(("CLAUDE", "ROOMMATES_")) or k == "AI_AGENT"]:
        monkeypatch.delenv(k, raising=False)
    for k in ("HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"):
        monkeypatch.setenv(k, env[k])
    return env


@pytest.fixture
def load_cli():
    """Import a bin/ script (no .py extension) as a module."""

    def load(name: str):
        path = os.path.join(BIN, name) if not name.endswith(".py") else os.path.join(PLUGIN, name)
        mod_name = "rm_dev_" + os.path.basename(name).replace("-", "_").replace(".py", "")
        loader = importlib.machinery.SourceFileLoader(mod_name, path)
        spec = importlib.util.spec_from_loader(mod_name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    return load


@pytest.fixture
def servers(denv):
    """Start `dev-server run` in the background; stops every server it started at teardown."""
    started: list = []

    def start(
        name: str, port: int | None = None, cmd: list | None = None, args: tuple = (), session: str | None = None, cwd: str | None = None
    ):
        if cmd is None:
            cmd = [sys.executable, TINY_SERVER, str(port)]
        env = dict(denv)
        if session is not None:
            env["CLAUDE_CODE_SESSION_ID"] = session
        argv = [sys.executable, os.path.join(BIN, "dev-server"), "run", name]
        if port is not None:
            argv += ["--port", str(port)]
        argv += [*args, "--", *cmd]
        log = open(os.path.join(denv.tmp, f"runner-{name}-{len(started)}.out"), "w+")  # noqa: SIM115
        p = subprocess.Popen(argv, env=env, cwd=cwd or denv.tmp, stdout=log, stderr=subprocess.STDOUT)
        p.out = log  # type: ignore[attr-defined]
        started.append(p)
        if port is not None:
            assert wait_for(lambda: port_open(port) or p.poll() is not None, 15), f"{name} did not listen on {port}"
            log.seek(0)
            assert p.poll() is None, log.read()
        return p

    yield start
    for p in started:
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()
        p.out.close()
    # Anything still registered under this test's private state dir was started by this test.
    reg = denv.state("dev-servers")
    if os.path.isdir(reg):
        for f in os.listdir(reg):
            if f.endswith(".json"):
                with open(os.path.join(reg, f), encoding="utf-8") as fh:
                    pgid = json.load(fh).get("pgid")
                if pgid:
                    try:
                        os.killpg(int(pgid), signal.SIGKILL)
                    except OSError:
                        pass


@pytest.fixture
def fake_engine(denv, tmp_path):
    """A docker stand-in that records calls and keeps containers in a JSON file."""
    state = tmp_path / "engine-state.json"
    calls = tmp_path / "engine-calls.jsonl"
    wrapper = tmp_path / "fake-docker"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_ENGINE}" "$@"\n')
    wrapper.chmod(0o755)
    denv["ROOMMATES_TEST_PG_ENGINE"] = str(wrapper)
    denv["FAKE_ENGINE_STATE"] = str(state)
    denv["FAKE_ENGINE_CALLS"] = str(calls)

    class Fake:
        path = str(wrapper)

        @staticmethod
        def containers() -> dict:
            return json.loads(state.read_text()) if state.exists() else {}

        @staticmethod
        def save(data: dict) -> None:
            state.write_text(json.dumps(data))

        @staticmethod
        def calls() -> list:
            if not calls.exists():
                return []
            return [json.loads(line) for line in calls.read_text().splitlines()]

        @staticmethod
        def verbs() -> list:
            return [c[0] if c[0] != "exec" else f"exec {c[2]}" for c in Fake.calls()]

    return Fake
