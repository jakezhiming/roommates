"""memcore, mem-watch and stop-idle-sessions against fake process tables and registries."""

from __future__ import annotations

import datetime
import json
import signal
import subprocess

import memcore
import pytest
from memfakes import GB, Clock, load_bin, mem, proc, shell_cmd

mw = load_bin("mem-watch")
sis = load_bin("stop-idle-sessions")

NOW = 1_800_000_000.0
HOUR_MS = 3600 * 1000


# --- thresholds -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "total,expect",
    [
        (8, {"floor_gb": 1.5, "warn_gb": 2.0, "reap_gb": 1.5, "kill_gb": 1.0}),
        (16, {"floor_gb": 2.4, "warn_gb": 3.2, "reap_gb": 1.9, "kill_gb": 1.0}),
        (32, {"floor_gb": 4.8, "warn_gb": 6.4, "reap_gb": 3.8, "kill_gb": 1.9}),
        (128, {"floor_gb": 6.0, "warn_gb": 8.0, "reap_gb": 6.0, "kill_gb": 2.5}),
    ],
)
def test_thresholds_scale_with_ram(total, expect):
    assert memcore.thresholds({}, total * GB) == pytest.approx(expect)


def test_thresholds_from_config():
    cfg = {"memory": {"floor_gb": 3, "warn_gb": "auto", "kill_gb": True, "reap_gb": "lots"}}
    t = memcore.thresholds(cfg, 16 * GB)
    assert t["floor_gb"] == 3.0 and t["warn_gb"] == 3.2 and t["kill_gb"] == 1.0 and t["reap_gb"] == 1.9
    assert memcore.num({"memory": {"x": "7"}}, "memory.x", 4) == 4


# --- the process table ----------------------------------------------------------------------------

SESSION, SELF = 500, 990


def machine() -> dict:
    """A Claude Code session with an MCP server, a big test job (plus a dev server it started
    with setsid), a small job, a job hosting tmux, and the job mem-watch itself runs in."""
    return {
        1: proc(0, "/sbin/init"),
        SESSION: proc(1, "/opt/claude/bin/claude --resume", sid=SESSION, start="5000", rss_gb=0.4),
        510: proc(SESSION, "node /opt/mcp-server-demo/index.js", sid=SESSION, rss_gb=0.5),
        600: proc(SESSION, shell_cmd("npx jest --maxWorkers=2"), sid=SESSION, rss_gb=0.01),
        601: proc(600, "node /repo/node_modules/jest-worker/build/processChild.js", sid=SESSION, rss_gb=1.5),
        602: proc(600, "node /repo/node_modules/jest-worker/build/processChild.js", sid=SESSION, rss_gb=1.5),
        603: proc(600, "next-server (v15)", sid=603, rss_gb=4.0),  # setsid: its own session
        604: proc(603, "node next-worker", sid=603, rss_gb=1.0),
        700: proc(SESSION, shell_cmd("python small.py"), sid=SESSION),
        701: proc(700, "python3 small.py", sid=SESSION, rss_gb=0.5),
        800: proc(SESSION, shell_cmd("tmux new -s demo"), sid=SESSION),
        801: proc(800, "tmux new -s demo", sid=SESSION, rss_gb=3.0),
        802: proc(801, "python3 in-tmux.py", sid=SESSION, rss_gb=2.0),
        980: proc(SESSION, shell_cmd("mem-watch --dry-run"), sid=SESSION),
        981: proc(980, "python3 huge.py", sid=SESSION, rss_gb=5.0),
        SELF: proc(980, "python3 mem-watch --dry-run", sid=SESSION),
    }


def test_agent_jobs_selection():
    jobs = memcore.agent_jobs(machine(), exclude={SELF}, cwd_of=lambda pid: f"/work/{pid}")
    by_root = {j["root"]: j for j in jobs}
    assert set(by_root) == {600, 700, 800}  # not the job mem-watch runs in
    assert sorted(by_root[600]["pids"]) == [600, 601, 602]  # not the setsid dev server or its worker
    assert by_root[600]["rss"] == pytest.approx(3.01 * GB, rel=1e-3)
    assert by_root[800]["pids"] == [800]  # tmux and what runs inside it are never part of a job
    assert jobs[0]["root"] == 600 and by_root[600]["label"] == "npx jest --maxWorkers=2" and by_root[600]["cwd"] == "/work/600"


def test_nested_tool_shell_counts_once():
    t = {1: proc(0, "init"), 10: proc(1, "claude"), 11: proc(10, shell_cmd("a")), 12: proc(11, shell_cmd("b"), rss_gb=1)}
    jobs = memcore.agent_jobs(t, cwd_of=lambda pid: "/work")
    assert [j["root"] for j in jobs] == [11] and jobs[0]["pids"] == [11, 12]


def test_families_group_sessions_and_tools():
    fams = {f: (b, n) for b, f, n in memcore.families(machine(), {SESSION})}
    assert fams["Claude Code sessions"][1] == 1
    assert fams["JS test workers"] == (pytest.approx(3 * GB, rel=1e-3), 2)
    assert "MCP servers" in fams and "dev servers" in fams and "Bash tool shells" in fams


def test_tool_shell_command_fallback():
    assert memcore.tool_shell_command("bash -c ls") == "bash -c ls"


def test_registry_and_session_ancestor(isolated):
    reg = isolated / "claude" / "sessions"
    (reg / f"{SESSION}.json").write_text(json.dumps({"pid": SESSION, "procStart": "5000", "status": "idle"}))
    (reg / "77.json").write_text("{broken")
    (reg / "notapid.json").write_text("{}")
    entries = memcore.read_registry()
    assert [e["pid"] for e in entries] == [SESSION]
    assert memcore.live_session_pids(machine(), entries) == {SESSION}
    assert memcore.session_ancestor(machine(), SELF) == SESSION
    assert memcore.session_ancestor({5: proc(1, "x")}, 5) == 0


def test_transcript_mtime(isolated):
    proj = isolated / "claude" / "projects" / "-demo"
    proj.mkdir(parents=True)
    (proj / "abc-123.jsonl").write_text("{}\n")
    assert memcore.newest_transcript_mtime("abc-123") is not None
    assert memcore.newest_transcript_mtime("../etc") is None and memcore.newest_transcript_mtime("") is None


# --- stop-idle-sessions ---------------------------------------------------------------------------


class FakeWorld(mw.Watch):
    def __init__(self, procs, entries=(), available=10.0, swap=0.0, total=16.0, transcripts=None, cfg=None, pid=SELF, session_id=""):
        super().__init__(cfg or {})
        self.table, self.entries = procs, list(entries)
        self.mem = mem(available, total, swap)
        self.transcripts = transcripts or {}
        self.clock = Clock(NOW)
        self.pid, self.session_id = pid, session_id
        self.killed, self.notes, self.logs, self.oom = [], [], [], []
        self.containers, self.inspected = {}, []
        self.state = {}
        self.turns = {}

    def memory(self):
        return self.mem

    def procs(self):
        return self.table

    def registry(self):
        return self.entries

    def transcript_mtime(self, sid):
        return self.transcripts.get(sid)

    def turn_time(self, sid):
        return self.turns.get(sid)

    def now(self):
        return self.clock.now()

    def cwd(self, pid):
        return f"/work/{pid}"

    def kill(self, pid, sig):
        if pid not in self.table:
            raise ProcessLookupError(pid)
        self.killed.append((pid, sig))

    def notify(self, title, body):
        self.notes.append((title, body))
        return "fake"

    def log(self, name, msg):
        self.logs.append((name, msg))

    def oom_events(self, since):
        return self.oom

    def test_pg_container(self, engine, cid):
        self.inspected.append((engine, cid))
        return self.containers.get(cid, "")

    def load_state(self):
        return dict(self.state)

    def save_state(self, state):
        self.state = dict(state)


def entry(pid, status="idle", idle_h=2.0, start="1", sid=None, name=None, **kw):
    d = {"pid": pid, "procStart": start, "status": status, "statusUpdatedAt": (NOW - idle_h * 3600) * 1000, "sessionId": sid or f"s{pid}"}
    d["name"] = name or f"demo {pid}"
    d.update(kw)
    return d


def sessions_machine():
    t = {1: proc(0, "init")}
    for pid in range(501, 513):
        t[pid] = proc(1, "claude", sid=pid, start="1", rss_gb=0.6)
    t[502]["start"] = "2"  # pid reused since the registry entry was written
    t[5061] = proc(506, shell_cmd("sleep 600"), sid=506)  # a background task
    t[SELF] = proc(507, "python3 stop-idle-sessions", sid=507)  # run from session 507
    return t


def sessions_entries():
    e = [
        entry(501),
        entry(502),
        entry(503, status="busy"),
        entry(504, idle_h=0.5),
        entry(505),
        entry(506),
        entry(507),
        entry(508, sid="me"),
        entry(510),  # its process is gone: a stale entry
        entry(511, idle_h=3),
        entry(512, idle_h=1.5),
    ]
    e.append({"pid": 509, "procStart": "1", "status": "idle", "sessionId": "s509"})  # no statusUpdatedAt
    return e


def world_for_sessions(**kw):
    t = sessions_machine()
    t.pop(510)
    return FakeWorld(t, sessions_entries(), transcripts={"s505": NOW - 300, "s501": NOW - 7200}, session_id="me", **kw)


def test_stop_idle_selection_rules():
    w = world_for_sessions()
    lines, stopped = memcore.stop_idle(w, 60)
    assert [p for p, _, _ in stopped] == [511, 501, 512]  # longest idle first
    assert w.killed == [(511, signal.SIGTERM), (501, signal.SIGTERM), (512, signal.SIGTERM)]
    text = "\n".join(lines)
    assert "keep 502 'demo 502': registry entry is for an earlier process" in text
    assert "keep 503 'demo 503': busy for 120 min" in text
    assert "keep 504 'demo 504': idle for 30 min" in text
    assert "keep 505 'demo 505': transcript written 5 min ago" in text
    assert "keep 506 'demo 506': 1 Bash tool shell(s) running" in text
    assert "keep 507 'demo 507': this session" in text
    assert "keep 508 'demo 508': this session" in text
    assert "keep 509 's509': no status time" in text
    assert "510" not in text
    assert [m for _, m in w.logs][0].startswith("stopped 511 'demo 511': idle 180 min")


def test_stop_idle_dry_run_stops_nothing():
    w = world_for_sessions()
    lines, would = memcore.stop_idle(w, 60, dry_run=True)
    assert w.killed == [] and w.logs == [] and len(would) == 3
    assert "would stop 511 'demo 511': idle 180 min" in lines


def test_stop_idle_pressure_mode():
    w = world_for_sessions(available=1.0)
    lines, stopped = memcore.stop_idle(w, 60, pressure_gb=2.0)
    # headroom 1.0: stop 511 (frees 0.6 -> 1.6), 501 (-> 2.2), then the target is reached
    assert [p for p, _, _ in stopped] == [511, 501]
    assert "keep 512 'demo 512': idle 90 min, but headroom target reached" in lines
    assert "headroom 1.0 GB < 2.0 GB, frees ~0.6 GB" in [ln for ln in lines if ln.startswith("stop 511")][0]


def test_stop_idle_pressure_not_needed():
    w = world_for_sessions(available=1.0, swap=4.0)  # swap counts for this mode
    lines, stopped = memcore.stop_idle(w, 60, pressure_gb=2.0)
    assert stopped == [] and w.killed == [] and lines == ["headroom 5.0 GB is not under 2.0 GB: nothing to do"]


def test_stop_idle_process_gone_or_forbidden():
    w = world_for_sessions()

    def kill(pid, sig):
        raise ProcessLookupError if pid == 511 else PermissionError

    w.kill = kill
    lines, stopped = memcore.stop_idle(w, 60)
    assert stopped == [] and "gone 511 'demo 511': exited before it was stopped" in lines
    assert "keep 501 'demo 501': not allowed to signal it" in lines


def test_stop_idle_cli(capsys):
    w = world_for_sessions()
    assert sis.main(["--dry-run", "--idle", "100"], world=w) == 0
    out = capsys.readouterr().out
    assert "would stop 511" in out and "would stop 501" in out and "keep 512 'demo 512': idle for 90 min" in out
    assert w.killed == []
    w.cfg = {"memory": {"idle_minutes": 170}}
    assert sis.main(["--dry-run"], world=w) == 0
    assert "would stop 501" not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["--idle", "0"], ["--pressure-gb", "-1"], ["--idle", "x"], ["--bogus"]])
def test_stop_idle_cli_bad_args(argv):
    with pytest.raises(SystemExit) as e:
        sis.main(argv, world=world_for_sessions())
    assert e.value.code == 2


# --- sessions the app reopens -------------------------------------------------------------------


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def test_newest_turn_time(isolated):
    proj = isolated / "claude" / "projects" / "-demo"
    proj.mkdir(parents=True)
    recs = [
        {"type": "user", "timestamp": iso(NOW - 7200)},
        {"type": "assistant", "timestamp": iso(NOW - 3600), "message": {"content": [{"timestamp": iso(NOW)}]}},
        {"type": "custom-title", "customTitle": "demo"},  # bookkeeping: no timestamp
        {"type": "user", "message": {"timestamp": iso(NOW)}},  # nested only: not a turn time
        {"type": "cost-state", "totalCostUSD": 1.0},
    ]
    (proj / "s1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs) + "{cut")
    assert memcore.newest_turn_time("s1") == pytest.approx(NOW - 3600, abs=0.01)
    # the turn sits before a bookkeeping tail bigger than the first window: the window grows
    big = json.dumps({"type": "api-request-blob", "data": "x" * (400 << 10)})
    (proj / "s2.jsonl").write_text(json.dumps({"type": "user", "timestamp": "2026-12-03T07:27:00"}) + "\n" + big + "\n")
    assert memcore.newest_turn_time("s2") == datetime.datetime(2026, 12, 3, 7, 27, tzinfo=datetime.timezone.utc).timestamp()
    assert memcore.newest_turn_time("s2", max_bytes=1 << 10) is None  # gave up before reaching it
    (proj / "s3.jsonl").write_text('{"type": "mode"}\n{"timestamp": "not a time"}\n')
    assert memcore.newest_turn_time("s3") is None
    assert memcore.newest_turn_time("missing") is None and memcore.newest_turn_time("../x") is None


def reopen(w, pid, start="9"):
    """The app restarts session `pid`'s process: same pid and session, a new start time."""
    w.table[pid] = proc(1, "claude", sid=pid, start=start, rss_gb=0.4)
    for e in w.entries:
        if e["pid"] == pid:
            e["procStart"] = start


def stopped_then_reopened():
    """511 is stopped at NOW, then the app reopens it 30 min later; it idles 2 h more."""
    w = world_for_sessions()
    w.turns = {"s511": NOW - 3 * 3600}  # its last turn, before the stop
    memcore.stop_idle(w, 60)
    assert 511 in [p for p, _ in w.killed]
    assert w.load_stops()["s511"]["at"] == NOW and w.load_stops()["s511"]["start"] == "1"
    reopen(w, 511)
    w.clock.t = NOW + 3 * 3600
    w.killed, w.logs = [], []
    return w


def test_reopened_session_is_kept_and_logged_once():
    w = stopped_then_reopened()
    lines, stopped = memcore.stop_idle(w, 60)
    assert 511 not in [p for p, _, _ in stopped] and 511 not in [p for p, _ in w.killed] and w.killed
    want = "keep 511 'demo 511': reopened with no new turn since it was stopped at "
    keep = [ln for ln in lines if ln.startswith(want)]
    assert len(keep) == 1 and keep[0].endswith("; close it in the app to free ~409 MB")
    assert [m for _, m in w.logs if m.startswith(want)] == keep
    w.logs = []
    lines, _ = memcore.stop_idle(w, 60)  # the next run: still kept, not logged again
    assert any(ln.startswith(want) for ln in lines) and not any(m.startswith(want) for _, m in w.logs)
    reopen(w, 511, start="10")  # reopened once more: one new log line
    memcore.stop_idle(w, 60)
    assert len([m for _, m in w.logs if m.startswith(want)]) == 1


def test_reopened_session_dry_run_shows_reason_and_writes_nothing(capsys):
    w = stopped_then_reopened()
    before = w.load_stops()
    assert sis.main(["--dry-run"], world=w) == 0
    out = capsys.readouterr().out
    assert "keep 511 'demo 511': reopened with no new turn since" in out and "would stop 511" not in out
    assert w.killed == [] and w.logs == [] and w.load_stops() == before


def test_reopened_session_with_a_new_turn_is_stopped():
    w = stopped_then_reopened()
    w.turns["s511"] = NOW + 600  # you wrote in it after the stop
    _, stopped = memcore.stop_idle(w, 60)
    assert 511 in [p for p, _, _ in stopped]
    assert w.load_stops()["s511"]["at"] == NOW + 3 * 3600 and w.load_stops()["s511"]["start"] == "9"


def test_stop_that_did_not_take_is_retried():
    w = stopped_then_reopened()
    reopen(w, 511, start="1")  # the very process that was signalled is still there
    _, stopped = memcore.stop_idle(w, 60)
    assert 511 in [p for p, _, _ in stopped]


def test_reopened_session_without_transcript_is_stopped():
    w = stopped_then_reopened()
    w.turns = {}  # can't tell whether there was a turn: today's behaviour
    _, stopped = memcore.stop_idle(w, 60)
    assert 511 in [p for p, _, _ in stopped]


def test_reopened_session_is_stopped_under_pressure():
    w = stopped_then_reopened()
    w.mem = mem(0.5)
    lines, stopped = memcore.stop_idle(w, 60, pressure_gb=2.0)
    assert [p for p, _, _ in stopped][0] == 511 and not any("reopened" in ln for ln in lines)


def test_old_stops_are_forgotten():
    w = stopped_then_reopened()
    w.save_stops({**w.load_stops(), "gone": {"at": NOW - 30 * 86400}, "bad": {"at": "x"}})
    w.clock.t = NOW + (memcore.STOP_MEMORY_DAYS + 1) * 86400
    _, stopped = memcore.stop_idle(w, 60)
    assert 511 in [p for p, _, _ in stopped]  # its stop was too long ago to count
    assert "gone" not in w.load_stops() and "bad" not in w.load_stops()


def test_stops_file_roundtrip(isolated):
    w = memcore.World({})
    assert w.load_stops() == {}
    w.save_stops({"s1": {"at": 1.0}, "junk": 3})
    assert w.load_stops() == {"s1": {"at": 1.0}} and str(isolated) in w.stops_path()
    with open(w.stops_path(), "w") as fh:
        fh.write("[broken")
    assert w.load_stops() == {}


# --- mem-watch ------------------------------------------------------------------------------------


def watch_world(available, swap=0.0, **kw):
    entries = [entry(SESSION, status="busy", start="5000")]
    return FakeWorld(machine(), entries, available=available, swap=swap, **kw)


def test_plenty_of_memory_does_nothing():
    w = watch_world(10.0, swap=4.0)
    assert mw.check(w) == [] and w.killed == [] and w.notes == [] and w.state["last_check"] == NOW


def test_kill_biggest_agent_job_then_sigkill():
    w = watch_world(0.8, swap=6.0)  # plenty of swap, almost no RAM: still acts
    lines = mw.check(w)
    assert {p for p, _ in w.killed} == {600, 601, 602} and {s for _, s in w.killed} == {signal.SIGTERM}
    assert w.killed[-1][0] == 600  # the shell last, after its children
    assert any(ln.startswith("SIGTERM agent job 600 (3.0 GB, 3 processes) in /work/600: npx jest") for ln in lines)
    assert w.notes[0][0] == "Memory critical: stopped an agent job"
    assert w.state["termed"] == {"root": 600, "start": "100"}
    w.killed.clear()
    mw.check(w)
    assert {s for _, s in w.killed} == {signal.SIGKILL}


def test_never_kills_servers_mcp_tmux_or_claude():
    w = watch_world(0.5)
    for pid in (601, 602):  # the test job is gone; what's left is big but protected
        w.table.pop(pid)
    w.table[603]["rss"] = 9 * GB
    lines = mw.check(w)
    assert w.killed == []
    assert "no agent job is big enough to stop" in lines[0]


def test_pid_reuse_gets_sigterm_not_sigkill():
    w = watch_world(0.5)
    w.state = {"termed": {"root": 600, "start": "99"}}  # an earlier process that had pid 600
    mw.check(w)
    assert {s for _, s in w.killed} == {signal.SIGTERM}


def test_recovery_clears_termed():
    w = watch_world(10.0)
    w.state = {"termed": {"root": 600, "start": "100"}}
    mw.check(w)
    assert "termed" not in w.state


def test_dry_run_acts_on_nothing():
    w = watch_world(0.5)
    w.oom = ["Out of memory: Killed process 4242 (node)"]
    lines = mw.check(w, dry_run=True)
    assert w.killed == [] and w.notes == [] and w.state == {} and w.logs == []
    assert any(ln.startswith("would send SIGTERM agent job 600") for ln in lines)
    assert any(ln.startswith("would notify: Memory: a process was OOM-killed") for ln in lines)


def test_warn_is_rate_limited():
    w = watch_world(3.0)  # 16 GB: warn under 3.2 GB headroom
    lines = mw.check(w)
    assert w.notes[0][0] == "Memory low" and "Biggest: " in w.notes[0][1] and "biggest:" in lines[0]
    w.clock.sleep(60)
    mw.check(w)
    assert len(w.notes) == 1
    w.clock.sleep(600)
    mw.check(w)
    assert len(w.notes) == 2


def test_warns_on_low_ram_despite_swap():
    w = watch_world(1.5, swap=8.0)  # headroom 9.5, but RAM is under twice the 1.0 kill line
    mw.check(w)
    assert w.notes and w.killed == []


def test_reap_stops_idle_sessions():
    t = machine()
    t[520] = proc(1, "claude", sid=520, start="1", rss_gb=1.0)
    entries = [entry(SESSION, status="busy", start="5000"), entry(520, idle_h=0.5)]
    w = FakeWorld(t, entries, available=1.5)  # under reap 1.9, above kill 1.0
    lines = mw.check(w)
    assert w.killed == [(520, signal.SIGTERM)]  # 30 min idle is enough under pressure (10 by default)
    assert any(ln.startswith("stop 520") for ln in lines)
    assert w.notes[0][0] == "Memory low: stopped 1 idle session(s)"


def test_oom_events_notify():
    w = watch_world(10.0)
    w.oom = ["Out of memory: Killed process 4242 (node) total-vm:1kB"]
    lines = mw.check(w)
    assert lines == ["OOM kill since last check: Out of memory: Killed process 4242 (node) total-vm:1kB"]
    assert w.notes[0][0] == "Memory: a process was OOM-killed"


def test_oom_in_a_test_pg_container_names_it():
    pg, other = "3" * 64, "9" * 64
    memcg = "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),oom_memcg=/system.slice/docker-{}.scope,task=postgres,pid=1"
    w = watch_world(10.0)
    w.containers = {pg: "roommates-test-pg-4f2a91c0"}
    w.oom = [
        memcg.format(pg),
        "Memory cgroup out of memory: Killed process 1 (postgres)",
        memcg.format(pg),
        f"oom-kill:constraint=CONSTRAINT_MEMCG,oom_memcg=/machine.slice/libpod-{other}.scope,task=node",
    ]
    lines = mw.check(w)
    assert w.inspected == [("docker", pg), ("podman", other)]  # once per container
    assert lines[0].startswith("OOM kill since last check (test-pg container roommates-test-pg-4f2a91c0): oom-kill:")
    assert lines[1].startswith("OOM kill since last check: Memory cgroup") and lines[3].startswith("OOM kill since last check: oom-kill")
    title, body = w.notes[0]
    assert body.startswith("test-pg database roommates-test-pg-4f2a91c0 outgrew its memory cap: raise [dev.test_pg] memory.")


def test_oom_without_a_container_inspects_nothing():
    w = watch_world(10.0)
    w.oom = ["oom-kill:constraint=CONSTRAINT_MEMCG,oom_memcg=/user.slice/user-1000.slice,task=node"]
    mw.check(w)
    assert w.inspected == [] and not w.notes[0][1].startswith("test-pg")


def test_test_pg_container_reads_the_label(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, out[argv[-1]], "")

    out = {"a": "1 /roommates-test-pg-x\n", "b": "<no value> /immich_postgres\n", "c": ""}
    monkeypatch.setattr(mw.subprocess, "run", run)
    monkeypatch.setattr(mw.rc, "which", lambda n: "/usr/bin/" + n)
    w = mw.Watch({})
    assert [w.test_pg_container("docker", c) for c in "abc"] == ["roommates-test-pg-x", "", ""]
    assert calls[0][:3] == ["/usr/bin/docker", "inspect", "-f"]
    monkeypatch.setattr(mw.rc, "which", lambda n: None)
    assert w.test_pg_container("podman", "a") == ""


def test_oom_events_parsing():
    calls = []

    def run(cmd):
        calls.append(cmd)
        if "-k" in cmd:
            return "Out of memory: Killed process 1 (node)\nsome other line\n"
        return 'earlyoom 1.7\nsending SIGTERM when mem <= 5%\nsending SIGTERM to process 9 uid 1000 "jest"\n'

    which = lambda n: "/usr/bin/journalctl" if n == "journalctl" else None  # noqa: E731
    ev = mw.oom_events(NOW - 60, NOW, run=run, platform="linux", which=which)
    assert ev == ["Out of memory: Killed process 1 (node)", 'sending SIGTERM to process 9 uid 1000 "jest"']
    assert calls[0][:3] == ["journalctl", "--since", f"@{int(NOW - 60)}"]


def test_oom_events_dmesg_fallback():
    up = 5000.0  # seconds since boot; dmesg stamps lines with the same clock
    recent, old = up - 10, up - 1000

    def run(cmd):
        assert cmd == ["dmesg"]
        return f"[{old:.6f}] Out of memory: Killed process 1 (a)\n[{recent:.6f}] Out of memory: Killed process 2 (b)\n"

    kw = {"run": run, "platform": "linux", "which": lambda n: None}
    assert mw.oom_events(NOW - 60, NOW, uptime=lambda: up, **kw) == ["Out of memory: Killed process 2 (b)"]
    assert mw.oom_events(NOW - 60, NOW, uptime=lambda: None, **kw) == []  # no /proc/uptime: report nothing


def test_oom_events_off_linux():
    def run(cmd):
        raise AssertionError("nothing to run off Linux")

    assert mw.oom_events(NOW - 60, NOW, run=run, platform="darwin") == []


def test_status_output():
    w = watch_world(10.0, swap=2.0)
    out = "\n".join(mw.status(w))
    assert "thresholds: warn < 3.2 GB headroom" in out and "heavy commands must leave 2.4 GB RAM" in out
    assert "Claude Code sessions" in out and "pid 600" in out and "pid 980" not in out


def test_main_modes(capsys):
    w = watch_world(10.0)
    assert mw.main(["--status"], world=w) == 0 and "biggest agent jobs" in capsys.readouterr().out
    assert mw.main(["--test-notify"], world=w) == 0 and "notification method: fake" in capsys.readouterr().out
    w.notify = lambda t, b: "none"
    assert mw.main(["--test-notify"], world=w) == 1
    assert mw.main(["--dry-run"], world=watch_world(0.5)) == 0
    assert "would send SIGTERM" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        mw.main(["--status", "--dry-run"], world=w)
    assert e.value.code == 2


def test_state_roundtrip(isolated):
    w = mw.Watch({})
    assert w.load_state() == {}
    w.save_state({"last_check": 1})
    assert w.load_state() == {"last_check": 1} and str(isolated) in w.state_path()
