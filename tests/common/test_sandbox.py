"""The agent-sandbox guard: inside Codex's sandbox every other session's process is hidden, so
roommates must not judge (or remove) their leases, and its CLIs must say so instead of crashing."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "common"))
import roommates_common as rc  # noqa: E402

CODEX_INIT = b"codex-linux-sandbox\0--sandbox-policy-cwd\0/w\0--\0sh\0-c\0echo hi\0"


def fake_proc(tmp_path, init: bytes | None) -> str:
    """A /proc with self/ns/pid (a plain file, so never the initial namespace's inode) and PID 1."""
    proc = tmp_path / "proc"
    (proc / "self" / "ns").mkdir(parents=True)
    (proc / "self" / "ns" / "pid").write_text("")
    if init is not None:
        (proc / "1").mkdir()
        (proc / "1" / "cmdline").write_bytes(init)
    return str(proc)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
@pytest.mark.parametrize(
    ("init", "want"),
    [
        (CODEX_INIT, "Codex's sandbox"),
        (b"/usr/bin/bwrap\0--unshare-pid\0", "a bubblewrap sandbox"),
        (b"/sbin/init\0", ""),  # a WSL2 distro: its own PID namespace, the agent and its peers in it
        (b"/lib/systemd/systemd\0", ""),
        (b"sh\0-c\0sleep infinity\0", ""),  # a container
        (b"node\0/app/server.js\0", ""),
        (None, ""),  # PID 1 can't be read
    ],
)
def test_sandbox_is_told_by_pid_1(tmp_path, init, want):
    assert rc.sandbox(fake_proc(tmp_path, init)) == want


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_initial_pid_namespace_is_never_a_sandbox(tmp_path, monkeypatch):
    proc = fake_proc(tmp_path, CODEX_INIT)
    monkeypatch.setattr(rc, "INITIAL_PID_NS", os.stat(os.path.join(proc, "self", "ns", "pid")).st_ino)
    assert rc.sandbox(proc) == ""


def test_codex_seatbelt_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_SANDBOX", "seatbelt")
    assert rc.sandbox(str(tmp_path / "no-proc")) == "Codex's sandbox"


def test_this_machine_is_not_a_sandbox():
    """The suite itself never runs in one (WSL, containers and CI hosts included)."""
    assert rc.sandbox() == ""
    assert rc.INITIAL_PID_NS == 4026531836


def test_sweep_removes_nothing_in_a_sandbox(tmp_path, monkeypatch):
    leases = rc.Leases("t", root=str(tmp_path))
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    leases.write("other", {"x": 1}, pid=p.pid, session="s1")  # looks dead from in here
    monkeypatch.setattr(rc, "_sandbox", ["Codex's sandbox"])
    called = []
    assert leases.sweep(on_dead=called.append) == [] and called == []
    assert leases.read("other") is not None
    monkeypatch.setattr(rc, "_sandbox", [""])
    assert [d["key"] for d in leases.sweep()] == ["other"]


# Each CLI that reads or changes other sessions' leases, with arguments that would otherwise act.
CLIS = [
    ("plugins/roommates-dev/bin/dev-server", ["ls"]),
    ("plugins/roommates-dev/bin/dev-server", ["stop", "--all"]),
    ("plugins/roommates-dev/bin/dev-server", ["run", "web", "--", "true"]),
    ("plugins/roommates-dev/bin/test-pg", ["ls"]),
    ("plugins/roommates-browser/bin/browser-lock", ["lock"]),
    ("plugins/roommates-sessions/bin/worktree-sweep", ["--dry-run"]),
]


@pytest.mark.parametrize(("cli", "args"), CLIS, ids=[f"{os.path.basename(c)} {' '.join(a)}" for c, a in CLIS])
def test_clis_refuse_in_a_sandbox_and_keep_others_entries(tmp_path, cli, args):
    home = tmp_path / "home"
    state = home / ".local" / "state" / "roommates" / "dev-servers"
    state.mkdir(parents=True)
    entry = {"key": "abcd1234-web", "name": "web", "pid": 999999, "pid_start": "1", "session": "abcd1234", "port": 18611}
    (state / "abcd1234-web.json").write_text(json.dumps(entry))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ROOMMATES_", "CLAUDE_", "XDG_", "CODEX_"))}
    env.update(HOME=str(home), CODEX_SANDBOX="seatbelt")
    r = subprocess.run([sys.executable, os.path.join(ROOT, cli), *args], capture_output=True, text=True, env=env, timeout=30, check=False)
    name = os.path.basename(cli)
    assert r.returncode == 1, r.stderr
    assert r.stderr.startswith(f"{name}: can't run inside Codex's sandbox:") and "Run this exact command outside the sandbox" in r.stderr
    assert "Traceback" not in r.stderr and r.stdout == ""
    assert json.loads((state / "abcd1234-web.json").read_text()) == entry


@pytest.mark.parametrize("cli", sorted({c for c, _ in CLIS}))
def test_help_still_works_in_a_sandbox(cli):
    env = dict(os.environ, CODEX_SANDBOX="seatbelt")
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, cli), "--help"], capture_output=True, text=True, env=env, timeout=30, check=False
    )
    assert r.returncode == 0 and r.stdout
