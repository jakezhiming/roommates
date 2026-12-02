#!/usr/bin/env python3
"""PreToolUse hook (Bash): keep parallel sessions from running the machine out of memory.

In order:
1. Cap test-runner workers. jest or vitest without a worker cap starts one worker per core, in
   every session that runs it. The hook adds `--maxWorkers=N` and tells Claude. A form where the
   flag can't be placed safely (inside `bash -c '...'`, a package script that chains commands)
   is denied with the command to run instead.
2. Deny fan-out: one command that starts more than N Python/Node processes at once.
3. Hold heavy commands (tests, typecheck, builds, dev servers) until RAM allows them, polling
   for up to `memory.wait_seconds`, then deny with the numbers. Never `ask`: that stalls an
   unattended session.
4. Book the memory an allowed heavy command will use, so two sessions can't both spend the
   same free RAM. A booking ends when its Bash tool shell exits (or its hold time runs out) and
   shrinks as RAM available drops after it was written.

Text inside quotes and heredoc bodies is data, not commands: `git commit -m "fix jest"` is not a
jest run. Fails open on any error (`rc.run_hook`). Kill switch: `[hooks] heavy-cmd-guard = false`
or `ROOMMATES_DISABLE=heavy-cmd-guard`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import Any, Callable

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "lib"))
sys.path.insert(0, os.path.join(_HERE, "..", "mem"))
import memcore  # noqa: E402
import roommates_common as rc  # noqa: E402

NAME = "heavy-cmd-guard"

# ---------------------------------------------------------------------------------------------
# Reading a command: mask data, split into simple commands, strip wrappers
# ---------------------------------------------------------------------------------------------

HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
SEP = re.compile(r"&&|\|\||\|&|[;|&\n()`]|\$\(")


def _heredoc_body(m: re.Match) -> str:
    s = m.group(0)
    head = s.index("\n") + 1
    return s[:head] + re.sub(r"[^\n]", "x", s[head:])


def mask_heredocs(command: str) -> str:
    """The command at the same length with heredoc bodies (and their end marker) replaced by `x`."""
    return HEREDOC.sub(_heredoc_body, command)


def mask(command: str) -> str:
    """The command at the same length with heredoc bodies and quoted text replaced by `x`, so
    offsets still map back to the original."""
    return QUOTED.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[-1], mask_heredocs(command))


_VAL = r"(?:=\S+|\s+\S+)"
PREFIX = re.compile(
    r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+"
    r"|(?:sudo|nice|ionice|time|exec|env|command|nohup|stdbuf)(?:\s+-\S+(?:\s+\d+)?)*\s+"
    r"|timeout(?:\s+-\S+)*\s+\S+\s+"
    rf"|uv\s+run(?:\s+(?:--(?:env-file|with|with-requirements|python|project|directory|package|extra|group|index)|-[pw]){_VAL}|\s+-\S+)*\s+"
    r"|(?:poetry|pipenv|hatch|pdm|rye)\s+run\s+"
    rf"|(?:npx|bunx|pnpx)(?:\s+(?:--package|-p){_VAL}|\s+-\S+)*\s+"
    r"|(?:npm|pnpm|yarn)\s+(?:exec|dlx)(?:\s+-\S+)*\s+"
    r"|(?:yarn|pnpm|bun)\s+(?=(?:jest|vitest|tsc|tsgo|vue-tsc|next|vite|playwright|cypress|nuxt|astro|webpack|pyright|mypy)(?:\s|$))"
    r"|(?:\S*/)?python[0-9.]*\s+-m\s+"
    r"|(?:\S*/)?node(?:\s+--\S+)*\s+(?=\S*(?:jest|vitest)(?:\.c?m?js)?(?:\s|$)))"
)


def segments(command: str, masked: str | None = None) -> list:
    """[(offset, text)] for each simple command, wrappers (`env X=1`, `timeout 60`, `npx`,
    `uv run`, ...) stripped. `text` is the masked view; offsets index the original."""
    masked = mask(command) if masked is None else masked
    out, start = [], 0
    bounds = []
    for m in SEP.finditer(masked):
        bounds.append((start, m.start()))
        start = m.end()
    bounds.append((start, len(masked)))
    for s, e in bounds:
        seg, off = masked[s:e], s
        while True:
            lead = len(seg) - len(seg.lstrip())
            seg, off = seg[lead:], off + lead
            m = PREFIX.match(seg)
            if not m or not m.end():
                break
            seg, off = seg[m.end() :], off + m.end()
        seg = seg.rstrip()
        if seg:
            out.append((off, seg))
    return out


# ---------------------------------------------------------------------------------------------
# Rule 1: test-runner worker caps
# ---------------------------------------------------------------------------------------------

JEST = re.compile(r"^(?:\S*/)?jest(?:\.c?js)?(?=\s|$)")
VITEST = re.compile(r"^(?:\S*/)?vitest(?:\.m?js)?(?=\s|$)(?:\s+(?:run|watch|dev|related|bench)(?=\s|$))?")
TEST_SCRIPT = re.compile(r"^(?:(npm|yarn|pnpm)\s+(?:run(?:-script)?\s+)?|(bun)\s+run\s+)(test(?::\S+)?)(?=\s|$)")
JEST_CAPPED = re.compile(
    r"(?:^|\s)(?:--maxWorkers|--max-workers|-w)(?:[=\s]*\d|=)|(?:^|\s)(?:--runInBand|-i|--listTests|--showConfig|--help|-h|--version)(?=[\s=]|$)"
)
VITEST_CAPPED = re.compile(
    r"(?:^|\s)(?:--maxWorkers|--max-workers)[=\s]|(?:^|\s)--no-file-parallelism(?=\s|$)|--fileParallelism[=\s]+false"
    r"|--pool(?:Options)?\.\w+\.max(?:Threads|Forks|Workers)|(?:^|\s)(?:list|--help|-h|--version)(?=\s|$)"
)
WORKERS = re.compile(r"(?:--maxWorkers|--max-workers|-w)[=\s]*(\d+)(?![\d%])")
SERIAL = re.compile(r"(?:^|\s)(?:--runInBand|-i|--no-file-parallelism)(?=\s|$)")
SCRIPT_REF = re.compile(r"^\s*(?:npm|yarn|pnpm|bun)\s+(?:run(?:-script)?\s+)?(\S+)\s*$")
CHAINED = re.compile(r"&&|\|\||[;|&]")
SHELL_C = re.compile(r"\b(?:ba|z|da)?sh\s+-l?c\s+(['\"])(.*?)(?<!\\)\1", re.S)


def _package_scripts(cwd: str) -> dict:
    try:
        with open(os.path.join(cwd, "package.json"), encoding="utf-8") as fh:
            scripts = json.load(fh).get("scripts") or {}
        return scripts if isinstance(scripts, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def script_runner(cwd: str, name: str) -> tuple:
    """(runner, script text) for a package.json script: runner is 'jest', 'vitest' or None,
    following `npm run other` references a few hops."""
    scripts = _package_scripts(cwd)
    text = scripts.get(name)
    for _ in range(3):
        if not isinstance(text, str):
            return None, ""
        m = SCRIPT_REF.match(text)
        if m and m.group(1) in scripts:
            text = scripts[m.group(1)]
            continue
        break
    if not isinstance(text, str):
        return None, ""
    if re.search(r"\bvitest\b", text):
        return "vitest", text
    if re.search(r"\bjest\b", text):
        return "jest", text
    return None, text


def _capped(runner: str, text: str) -> bool:
    return bool((JEST_CAPPED if runner == "jest" else VITEST_CAPPED).search(text))


def _cd_target(command: str, off: int, seg: str, cwd: str) -> str:
    m = re.match(r"cd\s+(\S+)$", seg)
    if not m:
        return cwd
    raw = command[off + m.start(1) : off + m.end(1)].strip("'\"")
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(raw)))


def test_runs(command: str, cwd: str) -> list:
    """Every jest/vitest run in the command: dicts with runner, offset (in the original), seg,
    capped, workers (None when uncapped), and how to add the flag (`insert_at`, `text`) or why
    it can't be added (`problem`)."""
    runs = []
    for off, seg in segments(command):
        if seg.startswith("cd ") or seg == "cd":
            cwd = _cd_target(command, off, seg, cwd)
            continue
        run: dict[str, Any] = {"offset": off, "seg": seg}
        m = JEST.match(seg) or VITEST.match(seg)
        if m:
            run["runner"] = "jest" if JEST.match(seg) else "vitest"
            run["capped"] = _capped(run["runner"], seg)
            run["insert_at"], run["prefix"] = off + m.end(), " "
        else:
            m = TEST_SCRIPT.match(seg)
            if not m:
                continue
            tool = m.group(1) or m.group(2)
            runner, text = script_runner(cwd, m.group(3))
            if runner is None:
                continue  # not a jest/vitest script (or no package.json here): leave it alone
            run["runner"] = runner
            run["capped"] = _capped(runner, seg) or _capped(runner, text)
            if not run["capped"] and CHAINED.search(text):
                run["problem"] = (
                    f"the `{m.group(3)}` script runs more than one command ({text!r}), so a flag added to it lands on the last one"
                )
            dd = re.search(r"\s--(?=\s|$)", seg[m.end() :])
            if tool == "npm" and dd:
                run["insert_at"], run["prefix"] = off + m.end() + dd.end(), " "
            else:
                run["insert_at"], run["prefix"] = off + m.end(), " -- " if tool == "npm" else " "
        wm = WORKERS.search(seg)
        run["workers"] = 1 if SERIAL.search(seg) else int(wm.group(1)) if wm else None
        runs.append(run)
    return runs


def cap_workers(command: str, cwd: str, workers: int) -> tuple:
    """(new command or None, problems). The new command has `--maxWorkers=N` after every
    uncapped jest/vitest; problems lists runs where the flag can't be placed safely."""
    flag = f"--maxWorkers={workers}"
    inserts, problems = [], []
    for run in test_runs(command, cwd):
        if run["capped"]:
            continue
        if "problem" in run:
            problems.append(run["problem"])
            continue
        inserts.append((run["insert_at"], run["prefix"] + flag))
    for m in SHELL_C.finditer(mask_heredocs(command)):
        inner_new, inner_problems = cap_workers(m.group(2), cwd, workers)
        if inner_new or inner_problems:
            fix = inner_new or m.group(2)
            problems.append(f"it runs inside `sh -c`, where quoting makes an edit unsafe; run it directly: {fix.strip()}")
    if not inserts:
        return None, problems
    out = command
    for pos, text in sorted(inserts, reverse=True):
        out = out[:pos] + text + out[pos:]
    return out, problems


# ---------------------------------------------------------------------------------------------
# Rule 2: fan-out
# ---------------------------------------------------------------------------------------------

RUNNER = re.compile(r"(?:^|[\s(;&|{])(?:\S*/)?(?:python[0-9.]*|pytest|node|tsx|ts-node|deno|bun|npx|bunx|uv\s+run|poetry\s+run)(?=\s|$)")
BG_AMP = re.compile(r"(?<![&>|<])&(?![&>])")
FOR_LOOP = re.compile(r"\bfor\s+\w+\s+in\s+([^;\n]*?)\s*(?:;|\n)\s*do\b(.*?)\bdone\b", re.S)
SEQ = re.compile(r"^\$\(\s*seq\s+(?:(\d+)\s+)?(\d+)\s*\)$")
BRACE = re.compile(r"^\{(\d+)\.\.(\d+)\}$")
XARGS = re.compile(r"\bxargs\b[^|;\n]*?(?:-P\s*|--max-procs[=\s]+)(\d+)([^\n]*)")
PARALLEL = re.compile(r"(?:^|[|;&(]\s*)parallel\b([^\n]*)", re.M)
FIRST_CMD = re.compile(r"[;|\n]|&&")
WAIT = re.compile(r"(?:^|[;\n]|&&)\s*wait(?=\s|;|$)", re.M)
UNBOUNDED = 10**6


def _loop_count(words: str) -> int:
    words = words.strip()
    m = SEQ.match(words) or BRACE.match(words)
    if m:
        lo, hi = int(m.group(1) or 1), int(m.group(2))
        return max(hi - lo + 1, 0)
    if re.search(r"[$*?`]", words):
        return UNBOUNDED  # a glob, a variable or a command substitution: can't count it
    return len(words.split()) or 1


def _bg_runners(text: str) -> int:
    """Interpreter launches in `text` that end with a backgrounding `&`."""
    parts, n = BG_AMP.split(text), 0
    for part in parts[:-1]:
        chunk = part.rstrip()
        if chunk.endswith(")"):  # `( python x.py ) &`: the whole subshell is one process at a time
            depth, i = 0, len(chunk) - 1
            while i >= 0:
                depth += {")": 1, "(": -1}.get(chunk[i], 0)
                if depth == 0:
                    break
                i -= 1
            chunk = chunk[max(i, 0) :]
        else:
            chunk = re.split(r"[;\n{]|&&|\|\||\bdo\b|\bthen\b", chunk)[-1]
        n += bool(RUNNER.search(chunk))
    return n


def _fanout_chunk(masked: str, raw: str, cpus: int) -> int:
    total = 0
    for m in FOR_LOOP.finditer(masked):
        bg = _bg_runners(m.group(2))
        if bg:
            total += min(UNBOUNDED, _loop_count(m.group(1)) * bg)
    total += _bg_runners(FOR_LOOP.sub(" ", masked))
    # xargs and parallel: find them in the masked view, read what they run in the raw one, so a
    # quoted `sh -c 'python ...'` still counts but a later `; python ...` doesn't.
    for m in XARGS.finditer(masked):
        if RUNNER.search(" " + _first_command(masked, raw, m.start(2), m.end(2))):
            total += UNBOUNDED if int(m.group(1)) == 0 else int(m.group(1))
    for m in PARALLEL.finditer(masked):
        line = _first_command(masked, raw, m.start(1), m.end(1))
        if not RUNNER.search(" " + line):
            continue
        j = re.search(r"(?:-j\s*|--jobs[=\s]+|-P\s*)(\d+)", line)
        total += int(j.group(1)) if j else cpus  # GNU parallel runs one job per core by default
    return total


def _first_command(masked: str, raw: str, start: int, end: int) -> str:
    cut = FIRST_CMD.search(masked, start, end)
    return raw[start : cut.start() if cut else end]


def fanout(command: str, cpus: int | None = None) -> int:
    """How many Python/Node processes one command starts at the same time. Batches separated
    by `wait` count separately; the biggest batch wins."""
    cpus = cpus or os.cpu_count() or 4
    masked, raw = mask(command), mask_heredocs(command)
    if not (BG_AMP.search(masked) or "xargs" in masked or "parallel" in masked):
        return 0
    m_chunks, r_chunks = WAIT.split(masked), WAIT.split(raw)
    if len(m_chunks) != len(r_chunks):
        m_chunks, r_chunks = [masked], [raw]
    return max(_fanout_chunk(m, r, cpus) for m, r in zip(m_chunks, r_chunks))


# ---------------------------------------------------------------------------------------------
# Rule 3: heavy commands and their cost
# ---------------------------------------------------------------------------------------------

_SCRIPT = r"^(?:(?:npm|yarn|pnpm)\s+(?:run(?:-script)?\s+)?|bun\s+run\s+)"
# name: (regex on a stripped, masked command, default GB, hold seconds, outlives its shell)
HEAVY_RULES = [
    (
        "build",
        re.compile(
            r"^(?:next|vite|nuxt|astro|remix|turbo)\s+build\b|^(?:cargo|go)\s+(?:build|test|run)\b|^docker\s+(?:buildx\s+)?build\b"
            r"|^docker\s+compose\s+build\b|^(?:\S*/)?(?:webpack|gradlew?|mvn)(?:\s|$)|^tsup\b|^esbuild\b|^rollup\b"
            + "|"
            + _SCRIPT
            + r"build(?::\S*)?(?=\s|$)"
        ),
        4.0,
        600,
        False,
    ),
    (
        "dev-server",
        re.compile(
            r"^(?:next|nuxt|astro|remix)\s+(?:dev|start)\b|^vite(?:\s+(?:dev|serve|preview))?(?=\s|$)|^(?:\S*/)?dev-server\s+run\s"
            + "|"
            + _SCRIPT
            + r"(?:dev|start|serve)(?::\S*)?(?=\s|$)"
        ),
        3.0,
        300,
        True,
    ),
    (
        "typecheck",
        re.compile(
            r"^(?:\S*/)?(?:tsc|tsgo|vue-tsc|mypy|pyright|basedpyright)(?=\s|$)"
            + "|"
            + _SCRIPT
            + r"(?:typecheck|type-check|tsc|check-types)(?::\S*)?(?=\s|$)"
        ),
        2.5,
        300,
        False,
    ),
    ("e2e", re.compile(r"^playwright\s+test\b|^cypress\s+run\b"), 2.5, 600, False),
    ("pytest", re.compile(r"^(?:\S*/)?py\.?test(?=\s|$)"), 1.5, 600, False),
    ("test-script", re.compile(_SCRIPT + r"test(?::\S*)?(?=\s|$)|^bun\s+test\b|^(?:npm|pnpm)\s+t(?=\s|$)"), 2.0, 600, False),
]
JS_TEST_BASE_GB = 0.5


def _user_rules(cfg: dict) -> list:
    out = []
    for r in rc.get(cfg, "memory.heavy", []) or []:
        if not isinstance(r, dict) or not isinstance(r.get("match"), str):
            continue
        try:
            rx = re.compile(r["match"])
        except re.error:
            continue
        cost = r.get("cost_gb", 2.0)
        hold = r.get("hold_seconds", 600)
        out.append((str(r.get("name") or r["match"])[:40], rx, float(cost), float(hold), bool(r.get("server", False))))
    return out


def classify(command: str, cfg: dict, cwd: str) -> dict | None:
    """The heaviest command in `command` as {name, seg, cost_gb, hold, server}, or None."""
    costs = rc.get(cfg, "memory.costs", {}) or {}
    default_workers = int(memcore.num(cfg, "memory.jest_max_workers", 4))
    found = []
    tests = {r["offset"]: r for r in test_runs(command, cwd)}
    user = _user_rules(cfg)
    for off, seg in segments(command):
        hit = None
        for name, rx, cost, hold, server in user:
            if rx.search(seg):
                hit = (name, cost, hold, server)
                break
        if hit is None and off in tests:
            run = tests[off]
            workers = run["workers"] or default_workers
            per = memcore.num(cfg, "memory.costs.js-test-worker", 0.4)
            cost = costs.get("js-tests") if isinstance(costs.get("js-tests"), (int, float)) else JS_TEST_BASE_GB + per * workers
            hit = ("js-tests", float(cost), 600, False)
        if hit is None:
            for name, rx, cost, hold, server in HEAVY_RULES:
                if rx.search(seg):
                    c = costs.get(name)
                    hit = (name, float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) else cost, hold, server)
                    break
        if hit:
            found.append({"name": hit[0], "seg": seg[:80], "cost_gb": hit[1], "hold": hit[2], "server": hit[3]})
    return max(found, key=lambda f: f["cost_gb"]) if found else None


# ---------------------------------------------------------------------------------------------
# Rule 4: bookings
# ---------------------------------------------------------------------------------------------

_NOISE = re.compile(r"[\s'\"\\]")


def command_key(command: str) -> str:
    """The command without quotes, backslashes and spaces: survives the tool shell's quoting."""
    return _NOISE.sub("", command)[:200]


class Env:
    """Everything the guard reads from the machine, replaceable in tests."""

    def __init__(
        self,
        memory: Callable[[], dict] = rc.memory,
        procs: Callable[..., dict] = memcore.read_procs,
        registry_entry: Callable[[int], Any] = memcore.read_registry_entry,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        bookings: rc.Leases | None = None,
        hook_pid: int | None = None,
        cpus: int | None = None,
    ):
        self.memory, self.procs, self.registry_entry, self.now, self.sleep = memory, procs, registry_entry, now, sleep
        self._bookings = bookings
        self.hook_pid = hook_pid if hook_pid is not None else os.getpid()
        self.cpus = cpus or os.cpu_count() or 4

    @property
    def bookings(self) -> rc.Leases:
        if self._bookings is None:
            self._bookings = rc.Leases("memory-bookings")
        return self._bookings


def _shell_running(b: dict, procs: dict) -> bool:
    owner = int(b.get("owner_pid") or 0)
    for p in procs.values():
        if (
            memcore.is_tool_shell(p)
            and (not owner or p["ppid"] == owner)
            and command_key(memcore.tool_shell_command(p["cmd"])).startswith(b.get("match_key", "\0"))
        ):
            return True
    return False


def booked_gb(env: Env, available_gb: float, cfg: dict, procs: dict) -> tuple:
    """(GB that live bookings still expect to use, live bookings). Ends bookings whose hold ran
    out, whose session is gone, or (after a grace period) whose tool shell exited; server
    bookings outlive their shell. The rest shrink by how far RAM available has dropped since the
    oldest of them was written: that memory is already in use, not still to come."""
    now, grace = env.now(), memcore.num(cfg, "memory.booking_grace_seconds", 5)
    live = []
    for b in env.bookings.all():
        try:
            ok = now < float(b["until"])
            owner = int(b.get("owner_pid") or 0)
            if ok and owner:
                tok = memcore.start_token(owner, procs)
                ok = tok is not None and (not b.get("owner_start") or str(tok) == str(b["owner_start"]))
            if ok and not b.get("server") and now - float(b["at"]) > grace:
                ok = _shell_running(b, procs)
            if not ok:
                env.bookings.remove(b["key"])
                continue
            live.append(b)
        except (KeyError, TypeError, ValueError):
            env.bookings.remove(str(b.get("key", "")))
    if not live:
        return 0.0, []
    drop = max(0.0, max(float(b["available_gb"]) for b in live) - available_gb)
    return max(0.0, sum(float(b["cost_gb"]) for b in live) - drop), live


def book(env: Env, heavy: dict, command: str, available_gb: float, cfg: dict, session: str, procs: dict) -> dict:
    owner = memcore.session_ancestor(procs, env.hook_pid, env.registry_entry)
    hold = min(float(heavy["hold"]), memcore.num(cfg, "memory.booking_max_seconds", 600))
    key = f"{int(env.now() * 1000)}-{env.hook_pid}-{os.urandom(3).hex()}"
    data = {
        "cost_gb": heavy["cost_gb"],
        "available_gb": available_gb,
        "at": env.now(),
        "until": env.now() + hold,
        "server": heavy["server"],
        "match_key": command_key(command),
        "label": heavy["seg"],
        "owner_pid": owner,
        "owner_start": memcore.start_token(owner, procs) if owner else None,
    }
    return env.bookings.write(key, data, pid=0, session=session)


# ---------------------------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------------------------

QUICK = re.compile(
    r"jest|vitest|test|&|xargs|parallel|tsc|tsgo|mypy|pyright|build|dev|start|serve|pytest|playwright|cypress|vite|next"
    r"|cargo|go\s|docker|webpack|gradle|mvn|tsup|esbuild|rollup|nuxt|astro|remix|preview"
)


def _flag(cfg: dict, key: str) -> bool:
    v = rc.get(cfg, "memory." + key, True)
    return v is not False


def _hold_deny(heavy: dict, avail: float, booked: float, floor: float, waited: float) -> str:
    left = avail - booked - heavy["cost_gb"]
    held = f", {booked:.1f} GB of it booked by heavy commands that just started" if booked >= 0.05 else ""
    return (
        f"Memory guard: waited {waited:.0f} s and `{heavy['seg']}` still doesn't fit. It needs ~{heavy['cost_gb']:.1f} GB "
        f"({heavy['name']}); RAM available is {avail:.1f} GB{held}, so it would leave {left:.1f} GB, under the "
        f"{floor:.1f} GB floor. Nothing ran. Don't ask the user to approve it. Say in one line which command is held "
        "and why, then do work that doesn't need it, or stop a dev server this session started that the task no "
        "longer needs, and retry once later. `mem-watch --status` shows the biggest users. Never stop other "
        "sessions' processes."
    )


def decide(event: dict, cfg: dict, env: Env | None = None) -> dict | None:
    """The hook's output as a dict, or None to stay silent. Waits (sleeps) while a heavy command
    doesn't fit, up to `memory.wait_seconds`."""
    if event.get("tool_name") != "Bash":
        return None
    tool_input = event.get("tool_input") or {}
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return None
    user_rules = _user_rules(cfg)
    if not QUICK.search(command) and not any(rx.search(command) for _, rx, *_ in user_rules):
        return None  # the common path: nothing here can be heavy
    env = env or Env()
    cwd = event.get("cwd") or os.getcwd()

    # 1. worker caps
    context, rewritten = [], None
    if _flag(cfg, "cap_workers"):
        workers = int(memcore.num(cfg, "memory.jest_max_workers", 4))
        new, problems = cap_workers(command, cwd, workers)
        if problems:
            return _deny(
                f"Memory guard: a jest/vitest run without a worker cap starts one worker per CPU core ({env.cpus} here), "
                f"in every session that runs it. I couldn't add --maxWorkers={workers} myself because "
                + "; and ".join(problems)
                + f". Re-run with --maxWorkers={workers} on the runner (or --runInBand for one or two test files)."
            )
        if new:
            if event.get("permission_mode") == "auto":
                # Auto mode reviews the command Claude wrote, and may refuse an edited one. Ask for the exact command.
                return _deny(
                    f"Memory guard: jest/vitest without a worker cap starts one worker per CPU core ({env.cpus} here). "
                    f"Run this instead, unchanged otherwise:\n{new}"
                )
            rewritten = new
            context.append(
                f"Memory guard added --maxWorkers={workers} to the test run (an uncapped run starts one worker per core, "
                f"{env.cpus} here, in every session that runs it). Pass a worker cap yourself next time."
            )
    final = rewritten or command

    # 2. fan-out
    limit = int(memcore.num(cfg, "memory.max_parallel", 4))
    if _flag(cfg, "deny_fanout"):
        n = fanout(final, env.cpus)
        if n > limit:
            many = "an unbounded number of" if n >= UNBOUNDED else str(n)
            return _deny(
                f"Memory guard: this starts {many} Python/Node processes at once (limit {limit}). Each one loads its own "
                "interpreter and data, and a fan-out like this is how parallel sessions fill RAM. Run one process with its "
                f"own concurrency setting, or at most {limit} at a time (`xargs -P {limit}`, or batches of {limit} with "
                "`wait` between them)."
            )

    # 3 and 4. hold until it fits, then book
    waited = 0.0
    if _flag(cfg, "hold_heavy"):
        heavy = classify(final, cfg, cwd)
        if heavy:
            mem = env.memory()
            floor = memcore.threshold(cfg, "floor_gb", mem["total"])
            wait_s = memcore.num(cfg, "memory.wait_seconds", 100)
            poll = max(0.01, memcore.num(cfg, "memory.poll_seconds", 3))
            start = env.now()
            while True:
                with env.bookings.locked():
                    mem = env.memory()
                    avail = mem["available"] / rc.GB
                    procs = env.procs(with_memory=False)
                    booked, _ = booked_gb(env, avail, cfg, procs)
                    fits = avail - booked - heavy["cost_gb"] >= floor
                    if fits:
                        book(env, heavy, final, avail, cfg, str(event.get("session_id") or ""), procs)
                waited = env.now() - start
                if fits:
                    break
                if waited + poll > wait_s:
                    return _deny(_hold_deny(heavy, avail, booked, floor, waited))
                env.sleep(poll)

    out: dict = {}
    if rewritten:
        # No permissionDecision: the edited command still goes through the normal permission
        # rules. ("allow" would auto-approve it, skipping a prompt the user may rely on.)
        out["hookSpecificOutput"] = {"hookEventName": "PreToolUse", "updatedInput": dict(tool_input, command=rewritten)}
    if waited >= 1:
        context.append(f"Memory guard held this command {waited:.0f} s until RAM allowed it.")
        out["systemMessage"] = f"Memory guard: waited {waited:.0f} s for memory, then ran it."
    if context:
        out.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})["additionalContext"] = " ".join(context)
    return out or None


def _deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}


def _hook(event: dict, cfg: dict) -> None:
    out = decide(event, cfg)
    if out:
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    rc.run_hook(NAME, _hook)
