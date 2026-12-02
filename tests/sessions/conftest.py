"""Shared helpers for the roommates-sessions tests: an isolated HOME, synthetic transcripts, and
temp git repos with a local bare "remote". Nothing here reads or writes the real ~/.claude."""

from __future__ import annotations

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates-sessions")
BIN = os.path.join(PLUGIN, "bin")


def load_cli(name: str):
    """Import an extensionless CLI from the plugin's bin/ as a module."""
    path = os.path.join(BIN, name)
    loader = importlib.machinery.SourceFileLoader("sessions_cli_" + name.replace("-", "_"), path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Point every location the plugin reads or writes at tmp_path."""
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "ROOMMATES_CONFIG": str(tmp_path / "config" / "roommates" / "config.toml"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    for k in ("CLAUDE_CODE_SESSION_ID", "ROOMMATES_DISABLE", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k, raising=False)
    return env


def write_config(text: str) -> None:
    p = os.environ["ROOMMATES_CONFIG"]
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(text)


def run_cli(name: str, *args: str, cwd: str | None = None, input: str | None = None, env: dict | None = None):
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run([sys.executable, os.path.join(BIN, name), *args], cwd=cwd, input=input, capture_output=True, text=True, env=e)


# ---------------------------------------------------------------------------------------------
# Synthetic transcripts
# ---------------------------------------------------------------------------------------------


def ts(t) -> str:
    """ISO timestamp (UTC, Z) from a datetime."""
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def user(text, at, cwd="/work/demo-app", **kw) -> dict:
    d = {
        "type": "user",
        "timestamp": ts(at),
        "cwd": cwd,
        "gitBranch": "main",
        "uuid": str(uuid.uuid4()),
        "message": {"role": "user", "content": text},
    }
    d.update(kw)
    return d


def tool_result(output, at, **kw) -> dict:
    content = [{"type": "tool_result", "tool_use_id": "toolu_1", "content": output}]
    return user(content, at, **kw)


def assistant(blocks, at, cwd="/work/demo-app", usage=None, **kw) -> dict:
    if isinstance(blocks, str):
        blocks = [{"type": "text", "text": blocks}]
    msg = {"role": "assistant", "content": blocks}
    if usage is not None:
        msg["usage"] = usage
    d = {"type": "assistant", "timestamp": ts(at), "cwd": cwd, "gitBranch": "main", "uuid": str(uuid.uuid4()), "message": msg}
    d.update(kw)
    return d


def tool_use(name, **inp) -> dict:
    return {"type": "tool_use", "id": "toolu_1", "name": name, "input": inp}


def usage(ttl="1h", context=50000) -> dict:
    cc = {"ephemeral_1h_input_tokens": 100 if ttl == "1h" else 0, "ephemeral_5m_input_tokens": 100 if ttl == "5m" else 0}
    return {"input_tokens": 10, "cache_read_input_tokens": context - 110, "cache_creation_input_tokens": 100, "cache_creation": cc}


def write_transcript(sid: str, records: list, project: str = "-work-demo-app", extra_lines: list | None = None) -> str:
    d = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", project)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, sid + ".jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")
        for line in extra_lines or []:
            fh.write(line + "\n")
    return path


def write_registry(sid: str, pid: int, name: str = "", proc_start: str | None = None, status: str = "idle") -> str:
    d = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "sessions")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{pid}.json")
    rec = {"pid": pid, "sessionId": sid, "cwd": "/work/demo-app", "name": name, "status": status, "updatedAt": 1}
    if proc_start is not None:
        rec["procStart"] = proc_start
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rec, fh)
    return path


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


# ---------------------------------------------------------------------------------------------
# Temp git repos
# ---------------------------------------------------------------------------------------------


def git(cwd, *args, check=True) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr}")
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A main checkout at tmp_path/code/app on `main`, cloned from a local bare remote, with one
    pushed commit."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    app = tmp_path / "code" / "app"
    git(tmp_path, "clone", "-q", str(remote), str(app))
    git(app, "checkout", "-q", "-B", "main")
    (app / "README.md").write_text("demo app\n")
    (app / "src").mkdir()
    (app / "src" / "cart.py").write_text("TOTAL = 1\n")
    (app / "logo.bin").write_bytes(b"\x00\x01\x02logo")
    (app / "old.txt").write_text("old\n")
    git(app, "add", "-A")
    git(app, "commit", "-q", "-m", "init")
    git(app, "push", "-q", "-u", "origin", "main")
    return app
