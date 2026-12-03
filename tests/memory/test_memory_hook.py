"""heavy-cmd-guard decisions with injected memory, process tables and a fake clock."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import heavy_cmd_guard as entry
import heavy_guard as g
import pytest
import roommates_common as rc
from memfakes import GB, PLUGIN, Clock, mem, proc, shell_cmd

HOOK = os.path.join(PLUGIN, "hooks", "heavy_cmd_guard.py")
SESSION = 500  # the fake Claude Code process
HOOK_PID = 900


def table(*extra: tuple) -> dict:
    """A fake process table: init, a Claude Code session, the hook under it via `sh -c`."""
    t = {
        1: proc(0, "/sbin/init"),
        SESSION: proc(1, "claude --resume", sid=SESSION, start="5000"),
        899: proc(SESSION, "sh -c python3 heavy_cmd_guard.py || true", sid=SESSION),
        HOOK_PID: proc(899, "python3 heavy_cmd_guard.py", sid=SESSION),
    }
    for pid, p in extra:
        t[pid] = p
    return t


class Fake:
    """A machine whose free memory follows a script and whose process table can change."""

    def __init__(self, tmp_path, available=(20.0,), total=16.0, procs=None):
        self.clock = Clock()
        self.available = list(available)
        self.total = total
        self.table = procs if procs is not None else table()
        self.env = g.Env(
            memory=self.memory,
            procs=lambda with_memory=True: self.table,
            registry_entry=lambda pid: {"pid": SESSION, "procStart": "5000"} if pid == SESSION else None,
            now=self.clock.now,
            sleep=self.clock.sleep,
            bookings=rc.Leases("memory-bookings", root=str(tmp_path / "state")),
            hook_pid=HOOK_PID,
            cpus=12,
        )

    def memory(self):
        a = self.available.pop(0) if len(self.available) > 1 else self.available[0]
        return mem(a, self.total)


def event(command: str, cwd: str = "/", **extra) -> dict:
    return dict({"tool_name": "Bash", "tool_input": {"command": command, "description": "d"}, "cwd": cwd, "session_id": "s-1"}, **extra)


CFG = {"memory": {"floor_gb": 2.0, "wait_seconds": 30, "poll_seconds": 3}}


def hso(out: dict) -> dict:
    return out["hookSpecificOutput"]


# --- the common path ----------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["git status", "ls -la", "uv run ruff check .", "cat README.md", "npm install"])
def test_common_path_stops_at_the_entry(command):
    assert not entry.might_be_heavy(event(command), CFG)


@pytest.mark.parametrize("command", ["npx jest", "npm run build", "python a.py &", "ls | xargs -P 8 python"])
def test_entry_passes_candidates(command):
    assert entry.might_be_heavy(event(command), CFG)


def test_entry_checks_user_rules():
    cfg = {"memory": {"heavy": [{"match": "("}, {"match": 7}, "x", {"match": r"^make\s+e2e"}]}}
    assert entry.might_be_heavy(event("make e2e"), cfg)
    assert not entry.might_be_heavy(event("make lint"), cfg)


BAD_EVENTS = [
    {},
    {"tool_name": "Edit"},
    {"tool_name": "Bash", "tool_input": {"command": 7}},
    {"tool_name": "Bash"},
    {"tool_name": "Bash", "tool_input": "x"},
]


@pytest.mark.parametrize("ev", BAD_EVENTS)
def test_ignores_other_events(ev):
    assert not entry.might_be_heavy(ev, CFG)
    assert g.decide(ev, CFG, g.Env(memory=None, procs=None)) is None


# --- rule 1: worker caps ------------------------------------------------------------------------


def test_rewrite_jest_without_permission_decision(tmp_path):
    f = Fake(tmp_path)
    out = g.decide(event("npx jest a.test.ts"), CFG, f.env)
    h = hso(out)
    assert h["updatedInput"] == {"command": "npx jest --maxWorkers=4 a.test.ts", "description": "d"}
    assert "permissionDecision" not in h  # the edited command still goes through normal permission rules
    assert "--maxWorkers=4" in h["additionalContext"] and "12 here" in h["additionalContext"]
    assert [b["match_key"] for b in f.env.bookings.all()] == [g.command_key("npx jest --maxWorkers=4 a.test.ts")]


def test_rewrite_applies_to_monitor_commands(tmp_path):
    """A test run Monitor starts gets the same cap. Under a `Bash` matcher Claude Code ignores a
    rewrite for Monitor commands, which is why hooks.json matches Bash|Monitor."""
    f = Fake(tmp_path)
    ev = dict(event("npx jest a.test.ts"), tool_name="Monitor")
    assert entry.might_be_heavy(ev, CFG)
    h = hso(g.decide(ev, CFG, f.env))
    assert h["updatedInput"] == {"command": "npx jest --maxWorkers=4 a.test.ts", "description": "d"}
    assert "permissionDecision" not in h


def test_rewrite_uses_configured_workers(tmp_path):
    out = g.decide(event("npx vitest run"), {"memory": {"jest_max_workers": 2}}, Fake(tmp_path).env)
    assert hso(out)["updatedInput"]["command"] == "npx vitest run --maxWorkers=2"


def test_auto_mode_denies_with_exact_command(tmp_path):
    out = g.decide(event("npx jest a.ts", permission_mode="auto"), CFG, Fake(tmp_path).env)
    h = hso(out)
    assert h["permissionDecision"] == "deny" and h["permissionDecisionReason"].endswith("\nnpx jest --maxWorkers=4 a.ts")


def test_unsafe_form_denied_with_command(tmp_path):
    out = g.decide(event("bash -c 'npx jest x'"), CFG, Fake(tmp_path).env)
    h = hso(out)
    assert h["permissionDecision"] == "deny" and "run it directly: npx jest --maxWorkers=4 x" in h["permissionDecisionReason"]


def test_cap_switch_off(tmp_path):
    cfg = {"memory": {"cap_workers": False, "floor_gb": 2.0}}
    out = g.decide(event("npx jest a.ts"), cfg, Fake(tmp_path).env)
    assert out is None  # allowed as written (and booked)


# --- rule 2: fan-out ----------------------------------------------------------------------------


def test_fanout_denied_with_advice(tmp_path):
    out = g.decide(event("for i in 1 2 3 4 5 6; do ( python run.py $i ) & done; wait"), CFG, Fake(tmp_path).env)
    r = hso(out)["permissionDecisionReason"]
    assert hso(out)["permissionDecision"] == "deny" and "starts 6 Python/Node processes at once (limit 4)" in r and "xargs -P 4" in r


def test_fanout_limit_and_switch(tmp_path):
    cmd = "for i in 1 2 3 4 5 6; do ( python run.py $i ) & done; wait"
    assert g.decide(event(cmd), {"memory": {"max_parallel": 6}}, Fake(tmp_path).env) is None
    assert g.decide(event(cmd), {"memory": {"deny_fanout": False}}, Fake(tmp_path).env) is None
    out = g.decide(event("ls | xargs -P 0 python x.py"), CFG, Fake(tmp_path).env)
    assert "an unbounded number of" in hso(out)["permissionDecisionReason"]


# --- rules 3 and 4: hold and book ---------------------------------------------------------------


def test_heavy_allowed_and_booked(tmp_path):
    f = Fake(tmp_path, available=(10.0,))
    assert g.decide(event("npx tsc --noEmit"), CFG, f.env) is None
    (b,) = f.env.bookings.all()
    assert b["cost_gb"] == 2.5 and b["available_gb"] == 10.0 and b["owner_pid"] == SESSION and b["owner_start"] == "5000"
    assert b["until"] == f.clock.now() + 300 and not b["server"] and b["session"] == "s-1"


def test_light_command_when_memory_is_low(tmp_path):
    assert g.decide(event("git log --oneline | head"), CFG, Fake(tmp_path, available=(0.3,)).env) is None


def test_waits_then_runs(tmp_path):
    # 4.0 - 2.5 = 1.5 < 2.0 floor; then 5.0 - 2.5 = 2.5 fits
    f = Fake(tmp_path, available=(4.0, 4.0, 4.0, 5.0))
    start = f.clock.now()
    out = g.decide(event("npx tsc --noEmit"), CFG, f.env)
    assert f.clock.now() - start == 6  # two polls of 3 s
    assert out["systemMessage"] == "Memory guard: waited 6 s for memory, then ran it."
    assert "held this command 6 s" in hso(out)["additionalContext"] and "permissionDecision" not in hso(out)
    assert len(f.env.bookings.all()) == 1


def test_denies_after_wait_with_numbers_never_asks(tmp_path):
    f = Fake(tmp_path, available=(4.0,))
    out = g.decide(event("npx tsc --noEmit"), CFG, f.env)
    h = hso(out)
    assert h["permissionDecision"] == "deny"
    r = h["permissionDecisionReason"]
    assert "waited 30 s" in r and "needs ~2.5 GB" in r and "RAM available is 4.0 GB" in r and "leave 1.5 GB" in r and "2.0 GB floor" in r
    assert "Don't ask the user to approve it" in r
    assert f.env.bookings.all() == []


def test_rewrite_and_wait_together(tmp_path):
    f = Fake(tmp_path, available=(3.0, 3.0, 6.0))  # the first read is for total RAM
    out = g.decide(event("npx jest a.ts"), CFG, f.env)
    assert hso(out)["updatedInput"]["command"] == "npx jest --maxWorkers=4 a.ts" and "systemMessage" in out


def test_hold_switch_off(tmp_path):
    f = Fake(tmp_path, available=(0.5,))
    assert g.decide(event("npm run build"), {"memory": {"hold_heavy": False}}, f.env) is None


def test_auto_floor_scales_with_total_ram(tmp_path):
    # 64 GB total: auto floor is 15% = 9.6, capped at 6.0. 9.0 - 2.5 = 6.5 fits; 8.0 - 2.5 = 5.5 doesn't.
    assert g.decide(event("npx tsc"), {}, Fake(tmp_path, available=(9.0,), total=64).env) is None
    out = g.decide(event("npx tsc"), {"memory": {"wait_seconds": 1}}, Fake(tmp_path, available=(8.0,), total=64).env)
    assert "6.0 GB floor" in hso(out)["permissionDecisionReason"]


def test_booking_prevents_double_spend(tmp_path):
    """Two sessions see the same 9 GB free; a dev server costs 3 and the floor is 2. Without
    bookings both start (9 - 3 = 6 each); with them the second sees 9 - 3 - 3 = 3, then a third
    sees 9 - 6 - 3 = 0 and is held."""
    cfg = {"memory": {"floor_gb": 2.0, "wait_seconds": 6, "poll_seconds": 3}}
    f = Fake(tmp_path, available=(9.0,))
    assert g.decide(event("npm run dev"), cfg, f.env) is None
    assert g.decide(event("npx vite"), cfg, f.env) is None
    out = g.decide(event("npx next dev"), cfg, f.env)
    assert "6.0 GB of it booked" in hso(out)["permissionDecisionReason"]


def test_booking_shrinks_as_memory_is_used(tmp_path):
    cfg = {"memory": {"floor_gb": 2.0, "wait_seconds": 1}}
    f = Fake(tmp_path, available=(10.0,))
    assert g.decide(event("npm run dev"), cfg, f.env) is None  # books 3.0 at 10.0
    assert g.decide(event("npm run build"), cfg, f.env) is None  # 10 - 3 - 4 = 3: books 4.0 at 10.0
    f.available = [7.0]  # the dev server used its 3 GB
    booked, live = g.booked_gb(f.env, 7.0, cfg, f.table)
    assert booked == pytest.approx(4.0) and len(live) == 2  # pooled: 7 booked minus 3 used, not 0
    f.available = [3.0]
    assert g.booked_gb(f.env, 3.0, cfg, f.table)[0] == 0.0


def test_booking_ends_when_its_shell_exits(tmp_path):
    cmd = "npx tsc --noEmit -p ."
    f = Fake(tmp_path, available=(10.0,))
    assert g.decide(event(cmd), CFG, f.env) is None
    shell = (1000, proc(SESSION, shell_cmd(cmd), sid=SESSION))
    f.table = table(shell)
    f.clock.sleep(2)  # inside the grace window: counts even without a shell
    assert g.booked_gb(f.env, 10.0, CFG, table())[0] == 2.5
    f.clock.sleep(10)
    assert g.booked_gb(f.env, 10.0, CFG, f.table)[0] == 2.5  # its shell is running
    other_session_shell = (1001, proc(77, shell_cmd(cmd), sid=77))
    assert g.booked_gb(f.env, 10.0, CFG, table(other_session_shell))[0] == 0.0  # only its own session's shells count
    assert f.env.bookings.all() == []


def test_server_booking_outlives_shell_until_hold(tmp_path):
    f = Fake(tmp_path, available=(10.0,))
    assert g.decide(event("dev-server run web --port 3100 -- npm run dev"), CFG, f.env) is None
    f.clock.sleep(60)
    assert g.booked_gb(f.env, 10.0, CFG, table())[0] == 3.0
    f.clock.sleep(241)  # past its 300 s hold
    assert g.booked_gb(f.env, 10.0, CFG, table())[0] == 0.0


def test_booking_ends_with_its_session(tmp_path):
    f = Fake(tmp_path, available=(10.0,))
    assert g.decide(event("npm run dev"), CFG, f.env) is None
    reused = table()
    reused[SESSION] = proc(1, "something else", start="9999")  # same pid, new process
    assert g.booked_gb(f.env, 10.0, CFG, reused)[0] == 0.0


def test_booking_hold_capped_by_config(tmp_path):
    f = Fake(tmp_path, available=(10.0,))
    g.decide(event("npm run build"), {"memory": {"booking_max_seconds": 30, "floor_gb": 1}}, f.env)
    assert f.env.bookings.all()[0]["until"] == f.clock.now() + 30


def test_corrupt_booking_is_dropped(tmp_path):
    f = Fake(tmp_path)
    f.env.bookings.write("bad", {"cost_gb": "x"}, pid=0)
    assert g.booked_gb(f.env, 10.0, CFG, f.table) == (0.0, [])
    assert f.env.bookings.all() == []


def test_no_session_found_matches_any_shell(tmp_path, monkeypatch):
    cmd = "uv run pytest -q"
    f = Fake(tmp_path, available=(10.0,), procs={HOOK_PID: proc(1, "python3 hook", sid=1)})
    f.env.registry_entry = lambda pid: None
    assert g.decide(event(cmd), CFG, f.env) is None
    assert f.env.bookings.all()[0]["owner_pid"] == 0
    f.clock.sleep(30)
    assert g.booked_gb(f.env, 10.0, CFG, {7: proc(1, shell_cmd(cmd))})[0] == 1.5


# --- the hook as a process: fail open, kill switch ----------------------------------------------


def run_hook(stdin: str, env_extra: dict | None = None):
    env = dict(os.environ)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, HOOK], input=stdin, capture_output=True, text=True, timeout=30, env=env)


GARBAGE = ["", "not json", "[1, 2]", '{"tool_name": "Bash", "tool_input": "x"}', '{"tool_name": "Bash", "tool_input": {"command": null}}']


@pytest.mark.parametrize("stdin", GARBAGE)
def test_hook_fails_open_on_garbage(stdin):
    r = run_hook(stdin)
    assert r.returncode == 0 and r.stdout == ""


def test_hook_fails_open_on_bad_config(tmp_path):
    (tmp_path / "config.toml").write_text("memory = = 1\n")
    r = run_hook(json.dumps(event("npx jest a.ts")))
    assert r.returncode == 0 and r.stdout == ""


def test_hook_process_rewrites(tmp_path):
    (tmp_path / "config.toml").write_text("[memory]\nhold_heavy = false\n")
    r = run_hook(json.dumps(event("npx jest a.ts")))
    assert r.returncode == 0
    assert json.loads(r.stdout)["hookSpecificOutput"]["updatedInput"]["command"] == "npx jest --maxWorkers=4 a.ts"


def test_hook_process_rewrites_under_codex(tmp_path):
    """Codex applies a rewrite only with permissionDecision allow (it then still runs its own
    approval check on the new command), so the hook adds it for a Codex event."""
    (tmp_path / "config.toml").write_text("[memory]\nhold_heavy = false\n")
    r = run_hook(json.dumps(event("npx jest a.ts", turn_id="t-1", model="m", permission_mode="default")))
    spec = json.loads(r.stdout)["hookSpecificOutput"]
    assert spec["permissionDecision"] == "allow" and spec["updatedInput"]["command"] == "npx jest --maxWorkers=4 a.ts"
    assert "--maxWorkers=4" in spec["additionalContext"]
    claude = json.loads(run_hook(json.dumps(event("npx jest a.ts"))).stdout)["hookSpecificOutput"]
    assert "permissionDecision" not in claude


@pytest.mark.parametrize("how", [{"ROOMMATES_DISABLE": "heavy-cmd-guard"}, {"ROOMMATES_DISABLE": "all"}, "config"])
def test_hook_kill_switch(tmp_path, how):
    if how == "config":
        (tmp_path / "config.toml").write_text("[hooks]\nheavy-cmd-guard = false\n")
        how = {}
    r = run_hook(json.dumps(event("for i in 1 2 3 4 5 6; do python x & done")), how)
    assert r.returncode == 0 and r.stdout == ""


def test_hook_crash_inside_decide_fails_open(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event("npx jest a"))))
    monkeypatch.setattr(g, "decide", lambda e, c: 1 / 0)
    with pytest.raises(SystemExit) as e:
        rc.run_hook(entry.NAME, entry.hook)
    assert e.value.code == 0 and capsys.readouterr().out == ""
    with open(os.path.join(rc.cache_dir(), "hooks.log")) as fh:
        assert "ZeroDivisionError" in fh.read()


def test_gb_constant():
    assert GB == rc.GB
