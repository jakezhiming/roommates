"""Process table, thresholds and session registry for roommates-memory.

Shared by the heavy-cmd-guard hook, `mem-watch` and `stop-idle-sessions`. Everything that reads
the machine (memory, processes, the session registry) is a plain function that callers can
replace with a fake, so the tests never touch real processes.

Terms used below:
- tool shell: the `bash -c 'source .../shell-snapshots/snapshot-*.sh ... eval <command>'` process
  Claude Code's Bash tool starts for each command. Its parent is the Claude Code process.
- agent job: one tool shell plus its descendants in the same Unix session. A server started with
  `setsid` (as `dev-server run` does) gets its own session, so it is never part of a job.
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Callable

import roommates_common as rc

GB = rc.GB

# ---------------------------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------------------------

# name: (fraction of total RAM, minimum GB, maximum GB) used when the config says "auto".
# On 16 GB: floor 2.4, warn 3.2, reap 1.9, kill 1.0. On 32 GB: 4.8, 6.4, 3.8, 1.9.
AUTO = {
    "floor_gb": (0.15, 1.5, 6.0),  # hook: a heavy command must leave this much RAM available
    "warn_gb": (0.20, 2.0, 8.0),  # mem-watch: notify under this headroom (RAM + swap)
    "reap_gb": (0.12, 1.5, 6.0),  # mem-watch: stop idle sessions under this headroom
    "kill_gb": (0.06, 1.0, 2.5),  # mem-watch: stop the biggest agent job under this much RAM
}


def threshold(cfg: dict, name: str, total_bytes: int) -> float:
    """A memory threshold in GB: the configured number, or the "auto" value for this machine."""
    frac, lo, hi = AUTO[name]
    v = rc.get(cfg, "memory." + name, "auto")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return min(hi, rc.scaled_gb("auto", frac, lo, total_bytes))


def thresholds(cfg: dict, total_bytes: int) -> dict:
    return {k: threshold(cfg, k, total_bytes) for k in AUTO}


def num(cfg: dict, key: str, default: float) -> float:
    """A numeric config value, falling back to the default for anything that isn't a number."""
    v = rc.get(cfg, key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    return v


# ---------------------------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------------------------

TOOL_SHELL = re.compile(r"shell-snapshots/snapshot-[^\s/]*\.sh")
# Never part of a job that mem-watch stops, wherever they sit in the tree.
PROTECTED = re.compile(r"(?:^|/)(?:tmux|screen|sshd|systemd|init)(?:[\s:]|$)|\bmcp\b|mcp-server|-mcp(?:\s|$)|@modelcontextprotocol/")


def claude_dir() -> str:
    """Claude Code's config folder: $CLAUDE_CONFIG_DIR, else ~/.claude."""
    return rc.expand(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")


def _linux_procs(with_memory: bool = True) -> dict:
    out = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat", encoding="utf-8", errors="replace") as fh:
                stat = fh.read()
            with open(f"/proc/{d}/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            rss = 0
            if with_memory:
                with open(f"/proc/{d}/status", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if line.startswith(("VmRSS:", "VmSwap:")):
                            rss += int(line.split()[1]) * 1024
        except (OSError, ValueError):
            continue
        rest = stat[stat.rindex(")") + 2 :].split()
        comm = stat[stat.index("(") + 1 : stat.rindex(")")]
        out[int(d)] = {"ppid": int(rest[1]), "sid": int(rest[3]), "start": rest[19], "comm": comm, "cmd": cmd or f"[{comm}]", "rss": rss}
    return out


def _ps_procs(with_memory: bool = True) -> dict:
    """macOS and other Unixes. The process group stands in for the session id, and `start` is
    left empty (filled per pid with rc.proc_start when needed). Untested on a real Mac."""
    r = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,pgid=,rss=,command="], capture_output=True, text=True, timeout=10, check=False)
    out = {}
    for line in r.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        pid, ppid, pgid, rss, cmd = parts
        comm = os.path.basename(cmd.split(" ", 1)[0])
        out[int(pid)] = {"ppid": int(ppid), "sid": int(pgid), "start": None, "comm": comm, "cmd": cmd, "rss": int(rss) * 1024}
    return out


def read_procs(with_memory: bool = True) -> dict:
    """pid -> {ppid, sid, start, comm, cmd, rss (bytes, RSS plus swap on Linux)}."""
    if os.path.isdir("/proc/self") and sys.platform.startswith("linux"):
        return _linux_procs(with_memory)
    return _ps_procs(with_memory)


def children_map(procs: dict) -> dict:
    kids: dict = {}
    for pid, p in procs.items():
        kids.setdefault(p["ppid"], []).append(pid)
    return kids


def descendants(pid: int, procs: dict, kids: dict | None = None) -> list:
    kids = kids if kids is not None else children_map(procs)
    out, stack = [], list(kids.get(pid, []))
    while stack:
        q = stack.pop()
        out.append(q)
        stack.extend(kids.get(q, []))
    return out


def ancestors(pid: int, procs: dict) -> list:
    """pid and every parent up to init (as far as the table knows)."""
    out, seen = [], set()
    while pid in procs and pid not in seen and pid > 0:
        seen.add(pid)
        out.append(pid)
        pid = procs[pid]["ppid"]
    return out


def is_tool_shell(p: dict) -> bool:
    return bool(TOOL_SHELL.search(p.get("cmd", "")))


def tool_shell_command(cmd: str) -> str:
    """The command a tool shell runs, unquoted: the text inside `eval '...'`."""
    m = re.search(r"\beval '(.*)'(?: < /dev/null)?(?: && pwd -P .*)?$", cmd, re.S)
    if not m:
        return cmd
    return m.group(1).replace("'\"'\"'", "'")


def agent_jobs(procs: dict, exclude: set | None = None, cwd_of: Callable[[int], str] | None = None) -> list:
    """One entry per outermost tool shell: {root, pids, rss, label, cwd}, biggest first.
    Members are the shell and its descendants in the shell's own session, minus protected
    processes (tmux, MCP servers...) and everything under them. `exclude` drops whole jobs
    whose members include one of those pids (the caller's own shell). `cwd_of` names a job's
    working folder (default: /proc/<pid>/cwd on Linux, "?" elsewhere)."""
    cwd_of = cwd_of or process_cwd
    kids = children_map(procs)
    exclude = exclude or set()
    jobs = []
    for pid, p in procs.items():
        if not is_tool_shell(p):
            continue
        parent = procs.get(p["ppid"])
        if parent and is_tool_shell(parent):
            continue  # a subshell of an outer tool shell
        members, stack = [], [pid]
        while stack:
            q = stack.pop()
            qp = procs.get(q)
            if not qp or qp["sid"] != p["sid"] or (q != pid and PROTECTED.search(qp["cmd"])):
                continue
            members.append(q)
            stack.extend(kids.get(q, []))
        if exclude & set(members):
            continue
        jobs.append(
            {
                "root": pid,
                "start": p.get("start"),
                "pids": members,
                "rss": sum(procs[m]["rss"] for m in members),
                "label": tool_shell_command(p["cmd"])[:160],
                "cwd": cwd_of(pid),
            }
        )
    return sorted(jobs, key=lambda j: -j["rss"])


def process_cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return "?"


FAMILIES = [  # first match wins, on the full command line
    ("JS test workers", re.compile(r"jest-worker|/jest/|\bjest\b|vitest")),
    ("pytest", re.compile(r"pytest")),
    ("TS language server", re.compile(r"tsserver")),
    ("Python language server", re.compile(r"pyright|pylance|jedi-language-server|pylsp")),
    ("typecheck", re.compile(r"(?:^|/)(?:tsc|tsgo|vue-tsc|mypy)(?:\s|$)|typescript/lib/_?tsc")),
    ("dev servers", re.compile(r"next-server|next dev|\bvite\b|webpack|turbopack|nodemon|uvicorn|gunicorn|flask run")),
    ("editors", re.compile(r"\.vscode-server|\.cursor-server|/code(?:-insiders)?\s|electron")),
    ("MCP servers", re.compile(r"\bmcp\b|mcp-server|-mcp(?:\s|$)|@modelcontextprotocol/")),
    ("databases", re.compile(r"postgres|mysqld|mariadbd|redis-server|mongod")),
    ("containers", re.compile(r"dockerd|containerd|com\.docker|podman")),
    ("browsers", re.compile(r"chrom(?:e|ium)|firefox|msedge")),
]


def families(procs: dict, session_pids: set | None = None) -> list:
    """[(bytes, family, process count)], biggest first. Registered Claude Code session processes
    are grouped as "Claude Code sessions"; unmatched processes are grouped by name."""
    usage: dict = {}
    counts: dict = {}
    session_pids = session_pids or set()
    for pid, p in procs.items():
        if pid in session_pids:
            fam = "Claude Code sessions"
        elif is_tool_shell(p):
            fam = "Bash tool shells"
        else:
            fam = next((name for name, rx in FAMILIES if rx.search(p["cmd"])), p["comm"] or "?")
        usage[fam] = usage.get(fam, 0) + p["rss"]
        counts[fam] = counts.get(fam, 0) + 1
    return sorted(((b, f, counts[f]) for f, b in usage.items()), key=lambda t: -t[0])


def top_line(procs: dict, session_pids: set | None = None, n: int = 3) -> str:
    return ", ".join(f"{f} {rc.gb(b)}" for b, f, _ in families(procs, session_pids)[:n])


# ---------------------------------------------------------------------------------------------
# Claude Code's session registry (~/.claude/sessions/<pid>.json)
# ---------------------------------------------------------------------------------------------


def read_registry(base: str | None = None) -> list:
    """Every parseable registry entry, as dicts with at least `pid` (int)."""
    out = []
    for f in glob.glob(os.path.join(base or claude_dir(), "sessions", "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            try:
                d["pid"] = int(d.get("pid") or os.path.basename(f)[:-5])
            except ValueError:
                continue
            out.append(d)
    return out


def start_token(pid: int, procs: dict) -> str | None:
    p = procs.get(pid)
    if p is None:
        return None
    return p.get("start") or rc.proc_start(pid)


def entry_is_live(entry: dict, procs: dict) -> bool:
    """The registry entry describes the process running under its pid now (pid reuse guard)."""
    pid = entry.get("pid") or 0
    tok = start_token(pid, procs)
    return tok is not None and entry.get("procStart") is not None and str(entry["procStart"]) == str(tok)


def live_session_pids(procs: dict, entries: list | None = None) -> set:
    entries = read_registry() if entries is None else entries
    return {e["pid"] for e in entries if entry_is_live(e, procs)}


def read_registry_entry(pid: int, base: str | None = None) -> dict | None:
    try:
        with open(os.path.join(base or claude_dir(), "sessions", f"{int(pid)}.json"), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    d["pid"] = int(pid)
    return d


def session_ancestor(procs: dict, start_pid: int, lookup: Callable[[int], Any] = read_registry_entry) -> int:
    """The Claude Code process above `start_pid`: the nearest ancestor with a live registry
    entry, else $CLAUDE_PID, else 0. (A hook runs as a child of the Claude Code process, as the
    Bash tool shell does later; the hook can't see that shell, which doesn't exist yet.)"""
    for pid in ancestors(start_pid, procs)[1:]:
        e = lookup(pid)
        if e and entry_is_live(e, procs):
            return pid
    v = os.environ.get("CLAUDE_PID", "")
    return int(v) if v.isdigit() and int(v) in procs else 0


def newest_transcript_mtime(session_id: str, base: str | None = None) -> float | None:
    if not session_id or not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        return None
    files = glob.glob(os.path.join(base or claude_dir(), "projects", "*", session_id + ".jsonl"))
    times = []
    for f in files:
        try:
            times.append(os.path.getmtime(f))
        except OSError:
            pass
    return max(times) if times else None


def _iso_epoch(ts: Any) -> float | None:
    if not isinstance(ts, str):
        return None
    try:
        d = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.timestamp()


def newest_turn_time(session_id: str, base: str | None = None, max_bytes: int = 16 << 20) -> float | None:
    """When the session last had a turn: the newest top-level `timestamp` in its transcript.
    The mtime can't tell: Claude Code also writes untimestamped bookkeeping records (title,
    cost, mode) when its process stops and when it starts again, with no turn in between.
    Reads from the end, a growing window at a time; None when there is no transcript or no
    timestamp in the last `max_bytes`."""
    if not session_id or not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        return None
    best = None
    for f in glob.glob(os.path.join(base or claude_dir(), "projects", "*", session_id + ".jsonl")):
        window, times = 256 << 10, []
        try:
            with open(f, "rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                while True:
                    fh.seek(max(0, size - window))
                    lines = fh.read(window).splitlines()
                    if window < size:
                        lines = lines[1:]  # the first line is cut
                    for line in lines:
                        if b'"timestamp"' not in line:
                            continue
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        t = _iso_epoch(rec.get("timestamp")) if isinstance(rec, dict) else None
                        if t is not None:
                            times.append(t)
                    if times or window >= min(size, max_bytes):
                        break
                    window *= 4
        except OSError:
            continue
        if times:
            best = max(best or 0.0, max(times))
    return best


# How long a stop is remembered, to spot a session reopened with no new turn since.
STOP_MEMORY_DAYS = 7


def split_reopened(candidates: list, entries: list, procs: dict, stopped: dict, turn_time: Callable[[str], Any]) -> tuple:
    """(candidates left, reopened): reopened is [(pid, label, session id, stop record)] for
    sessions this command stopped before that have had no turn since, now in a new process.
    The Claude desktop app restarts the process of a chat that is open in a tab or split, so
    stopping it again frees its memory only until the next restart. A stop record for this same
    process (pid and start time) means the stop didn't take: that one stays a candidate."""
    by_pid = {e["pid"]: e for e in entries}
    left, reopened = [], []
    for cand in candidates:
        pid = cand[1]
        sid = by_pid.get(pid, {}).get("sessionId") or ""
        rec = stopped.get(sid)
        if rec and not (rec.get("pid") == pid and str(rec.get("start")) == str(start_token(pid, procs))):
            last = turn_time(sid)
            if last is not None and last <= float(rec.get("at", 0)):
                reopened.append((pid, cand[2], sid, rec))
                continue
        left.append(cand)
    return left, reopened


def select_idle_sessions(
    entries: list,
    procs: dict,
    now: float,
    idle_seconds: float,
    self_pids: set,
    self_session: str = "",
    transcript_mtime: Callable[[str], Any] = newest_transcript_mtime,
) -> tuple:
    """Split registered sessions into (candidates, kept). A candidate is (idle seconds, pid,
    label); kept is a list of "keep <label>: <reason>" lines. Stop only when all hold: the entry
    matches the live process, status is idle for longer than the limit, the transcript is as
    quiet, no tool shell runs under it, and it isn't the session running this."""
    kids = children_map(procs)
    candidates, kept = [], []
    for e in sorted(entries, key=lambda e: e["pid"]):
        pid = e["pid"]
        if pid not in procs:
            continue  # a stale entry for a process that is gone: nothing to stop
        label = f"{pid} '{e.get('name') or e.get('sessionId') or '?'}'"
        if not entry_is_live(e, procs):
            kept.append(f"keep {label}: registry entry is for an earlier process with this pid")
            continue
        if pid in self_pids or (self_session and e.get("sessionId") == self_session):
            kept.append(f"keep {label}: this session")
            continue
        status, since = e.get("status"), e.get("statusUpdatedAt")
        if not isinstance(since, (int, float)) or isinstance(since, bool):
            kept.append(f"keep {label}: no status time in registry")
            continue
        idle_s = now - since / 1000.0
        if status != "idle" or idle_s < idle_seconds:
            kept.append(f"keep {label}: {status or 'no status'} for {idle_s / 60:.0f} min")
            continue
        mtime = transcript_mtime(e.get("sessionId") or "")
        if mtime is not None and now - mtime < idle_seconds:
            kept.append(f"keep {label}: transcript written {(now - mtime) / 60:.0f} min ago")
            continue
        busy = [q for q in descendants(pid, procs, kids) if is_tool_shell(procs[q])]
        if busy:
            kept.append(f"keep {label}: {len(busy)} Bash tool shell(s) running")
            continue
        candidates.append((idle_s, pid, label))
    return sorted(candidates, reverse=True), kept


def tree_rss(pid: int, procs: dict) -> int:
    return sum(procs[q]["rss"] for q in [pid, *descendants(pid, procs)] if q in procs)


def plan_stops(candidates: list, procs: dict, headroom_gb: float | None, target_gb: float | None) -> tuple:
    """(to stop: [(pid, label, why)], kept lines). Without a target every candidate goes;
    with one, longest idle first until the memory they free would lift headroom to it."""
    stops, kept = [], []
    head = headroom_gb
    for idle_s, pid, label in candidates:
        why = f"idle {idle_s / 60:.0f} min"
        if target_gb is not None and head is not None:
            if head >= target_gb:
                kept.append(f"keep {label}: {why}, but headroom target reached")
                continue
            freed = tree_rss(pid, procs) / GB
            why += f", headroom {head:.1f} GB < {target_gb:.1f} GB, frees ~{freed:.1f} GB"
            head += freed
        stops.append((pid, label, why))
    return stops, kept


# ---------------------------------------------------------------------------------------------
# The machine, as the CLIs see it (tests pass a fake)
# ---------------------------------------------------------------------------------------------


class World:
    """Every read of and action on the machine `mem-watch` and `stop-idle-sessions` make."""

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg if cfg is not None else {}
        self.pid = os.getpid()
        self.session_id = rc.session_id()

    def memory(self) -> dict:
        return rc.memory()

    def procs(self) -> dict:
        return read_procs()

    def registry(self) -> list:
        return read_registry()

    def transcript_mtime(self, session_id: str) -> float | None:
        return newest_transcript_mtime(session_id)

    def turn_time(self, session_id: str) -> float | None:
        return newest_turn_time(session_id)

    def stops_path(self) -> str:
        return os.path.join(rc.state_dir("memory"), "stopped-sessions.json")

    def load_stops(self) -> dict:
        """session id -> {at, pid, start, name}: the sessions stop_idle stopped, see split_reopened."""
        try:
            with open(self.stops_path(), encoding="utf-8") as fh:
                d = json.load(fh)
            return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_stops(self, stops: dict) -> None:
        rc.atomic_write(self.stops_path(), json.dumps(stops))

    def now(self) -> float:
        return time.time()

    def cwd(self, pid: int) -> str:
        return process_cwd(pid)

    def kill(self, pid: int, sig: int) -> None:
        os.kill(pid, sig)

    def notify(self, title: str, body: str) -> str:
        return rc.notify(title, body, self.cfg)

    def log(self, name: str, msg: str) -> None:
        rc.log(name, msg)


def headroom_gb(mem: dict) -> float:
    """RAM available plus free swap, in GB."""
    return (mem["available"] + mem.get("swap_free", 0)) / GB


def stop_idle(world: World, idle_minutes: float, pressure_gb: float | None = None, dry_run: bool = False) -> tuple:
    """Stop idle sessions. Returns (report lines, [(pid, label, why)] stopped or to stop).
    With `pressure_gb`, act only while headroom is under it, longest idle first.
    Without it, a session reopened with no new turn since its last stop is kept (split_reopened):
    stopping it again would only free its memory until the app restarts it. Under pressure it
    goes like any other, since then the memory matters more than the churn."""
    import signal

    mem = world.memory()
    head = headroom_gb(mem)
    if pressure_gb is not None and head >= pressure_gb:
        return [f"headroom {head:.1f} GB is not under {pressure_gb:.1f} GB: nothing to do"], []
    procs = world.procs()
    now = world.now()
    entries = world.registry()
    self_pids = set(ancestors(world.pid, procs))
    candidates, kept = select_idle_sessions(entries, procs, now, idle_minutes * 60, self_pids, world.session_id, world.transcript_mtime)
    loaded = world.load_stops()
    forget = now - STOP_MEMORY_DAYS * 86400
    stopped = {sid: r for sid, r in loaded.items() if isinstance(r.get("at"), (int, float)) and r["at"] >= forget}
    changed = len(stopped) != len(loaded)  # old stops dropped
    if pressure_gb is None:
        candidates, reopened = split_reopened(candidates, entries, procs, stopped, world.turn_time)
        for pid, label, _, rec in reopened:
            at = time.strftime("%Y-%m-%d %H:%M", time.localtime(rec["at"]))
            line = (
                f"keep {label}: reopened with no new turn since it was stopped at {at}; "
                f"close it in the app to free ~{tree_rss(pid, procs) // (1 << 20)} MB"
            )
            kept.append(line)
            noted = f"{pid}:{start_token(pid, procs)}"
            if not dry_run and rec.get("noted") != noted:  # log once per reopened process
                world.log("stop-idle-sessions", line)
                rec["noted"] = noted
                changed = True
    stops, more_kept = plan_stops(candidates, procs, head if pressure_gb is not None else None, pressure_gb)
    lines = kept + more_kept
    done = []
    sid_of = {e["pid"]: e.get("sessionId") for e in entries}
    for pid, label, why in stops:
        if dry_run:
            lines.append(f"would stop {label}: {why}")
            done.append((pid, label, why))
            continue
        try:
            world.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            lines.append(f"gone {label}: exited before it was stopped")
            continue
        except PermissionError:
            lines.append(f"keep {label}: not allowed to signal it")
            continue
        lines.append(f"stop {label}: {why}")
        world.log("stop-idle-sessions", f"stopped {label}: {why}")
        done.append((pid, label, why))
        if sid_of.get(pid):
            stopped[sid_of[pid]] = {"at": now, "pid": pid, "start": start_token(pid, procs), "name": label}
            changed = True
    if changed and not dry_run:
        world.save_stops(stopped)
    return lines, done
