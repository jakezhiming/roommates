#!/usr/bin/env python3
"""Benchmarks for roommates-memory's heavy-cmd-guard. Produces bench/memory/results.md.

  python3 bench/memory/bench_hook.py            print the results
  python3 bench/memory/bench_hook.py --write    also write bench/memory/results.md

1. Latency of decide() in-process, common path (a command that can't be heavy) and heavy path
   (a typecheck with plenty of memory: reads the real process table, takes the booking lock,
   writes a booking). Memory is injected so the heavy path never waits.
2. Latency of the hook as a process (python3 startup + import + decide), common path, which is
   what a Bash call actually pays.
3. Double-spend: N hook processes start at the same moment for the same expensive command,
   with injected memory that fits one of them. With bookings, one runs and the rest are held;
   without (booking turned off), all run.

Nothing here touches real Claude Code state: HOME, XDG dirs, the config and the Claude Code
folder all point at a temp dir, and only the process table is read for real (read-only).
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates-memory")
HOOK = os.path.join(PLUGIN, "hooks", "heavy_cmd_guard.py")
sys.path.insert(0, os.path.join(PLUGIN, "hooks"))
sys.path.insert(0, os.path.join(PLUGIN, "lib"))
sys.path.insert(0, os.path.join(PLUGIN, "mem"))

GB = 1024**3
COMMON = ["git status", "ls -la src", "grep -rn TODO .", "cat README.md", "uv run ruff check .", "git log --oneline | head -20"]


def isolate(tmp: str) -> None:
    for var in ("HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        os.makedirs(os.path.join(tmp, var.lower()), exist_ok=True)
        os.environ[var] = os.path.join(tmp, var.lower())
    os.environ["ROOMMATES_CONFIG"] = os.path.join(tmp, "config.toml")
    os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(tmp, "claude")
    os.environ.pop("ROOMMATES_DISABLE", None)


def _fmt(seconds: float) -> str:
    return f"{seconds * 1e6:.0f} µs" if seconds < 1e-3 else f"{seconds * 1e3:.1f} ms"


def stats(samples: list) -> str:
    s = sorted(samples)
    return f"median {_fmt(statistics.median(s))}, p95 {_fmt(s[int(len(s) * 0.95) - 1])} (n={len(s)})"


def event(cmd: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": ROOT, "session_id": "bench"}


def bench_in_process(runs: int, tmp: str) -> tuple:
    import heavy_cmd_guard as entry
    import heavy_guard as g
    import roommates_common as rc

    cfg: dict = {}
    common = []
    for i in range(runs):
        ev = event(COMMON[i % len(COMMON)])
        t = time.perf_counter()
        assert not entry.might_be_heavy(ev, cfg)
        common.append(time.perf_counter() - t)

    leases = rc.Leases("memory-bookings", root=os.path.join(tmp, "bookings"))
    env = g.Env(memory=lambda: {"total": 16 * GB, "available": 12 * GB, "swap_total": 0, "swap_free": 0}, bookings=leases)
    heavy = []
    for _ in range(runs):
        for b in leases.all():  # each run starts from an empty booking table
            leases.remove(b["key"])
        t = time.perf_counter()
        assert g.decide(event("npx tsc --noEmit"), cfg, env) is None
        heavy.append(time.perf_counter() - t)
    procs = len(g.memcore.read_procs(with_memory=False))
    return stats(common), stats(heavy), procs


def _time_process(argv: list, runs: int, stdin_for=None) -> list:
    samples = []
    for i in range(runs):
        data = stdin_for(i) if stdin_for else ""
        t = time.perf_counter()
        r = subprocess.run(argv, check=False, input=data, capture_output=True, text=True, timeout=30)
        samples.append(time.perf_counter() - t)
        assert r.returncode == 0 and r.stdout == "", r
    return samples


def bench_process(runs: int) -> list:
    """[(what, stats)]: the hook's common path as a process, and the layers under it."""
    lib = os.path.join(PLUGIN, "lib")
    return [
        ("the hook, common path", stats(_time_process([sys.executable, HOOK], runs, lambda i: json.dumps(event(COMMON[i % len(COMMON)]))))),
        ("`python3 -c pass` (interpreter start)", stats(_time_process([sys.executable, "-c", "pass"], runs))),
        (
            "`python3 -c 'import roommates_common'` (the shared library)",
            stats(_time_process([sys.executable, "-c", f"import sys; sys.path.insert(0, {lib!r}); import roommates_common"], runs)),
        ),
    ]


def _contender(args: tuple) -> str:
    tmp, start_at, use_bookings = args
    import heavy_guard as g
    import roommates_common as rc

    leases = rc.Leases("memory-bookings", root=os.path.join(tmp, "bookings"))
    env = g.Env(
        # 7 GB available of 16: a dev server costs 3, the floor is 2. One fits (7 - 3 = 4); two
        # don't (7 - 3 - 3 = 1).
        memory=lambda: {"total": 16 * GB, "available": 7 * GB, "swap_total": 0, "swap_free": 0},
        procs=lambda with_memory=True: {},
        registry_entry=lambda pid: None,
        bookings=leases,
    )
    if not use_bookings:
        g.booked_gb = lambda env, avail, cfg, procs: (0.0, [])
        g.book = lambda *a, **k: None
    cfg = {"memory": {"floor_gb": 2.0, "wait_seconds": 0.3, "poll_seconds": 0.1}}
    while time.time() < start_at:
        time.sleep(0.001)
    out = g.decide(event("npm run dev"), cfg, env)
    return "held" if out and out["hookSpecificOutput"].get("permissionDecision") == "deny" else "ran"


def bench_double_spend(trials: int, sessions: int, root: str) -> dict:
    res = {}
    ctx = mp.get_context("spawn")
    with ctx.Pool(sessions) as pool:
        for use in (True, False):
            counts = []
            for _ in range(trials):
                tmp = tempfile.mkdtemp(prefix="trial-", dir=root)
                start_at = time.time() + 0.3
                outcome = pool.map(_contender, [(tmp, start_at, use)] * sessions)
                counts.append(outcome.count("ran"))
            res["with bookings" if use else "without bookings"] = counts
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=300)
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--sessions", type=int, default=3)
    ap.add_argument("--write", action="store_true", help="write bench/memory/results.md")
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="rm-bench-")
    try:
        return run(args, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(args: argparse.Namespace, tmp: str) -> int:
    isolate(tmp)
    import roommates_common as rc

    common, heavy, nprocs = bench_in_process(args.runs, tmp)
    proc = bench_process(args.runs)
    ds = bench_double_spend(args.trials, args.sessions, tmp)
    mem = rc.memory()
    lines = [
        "# heavy-cmd-guard benchmark",
        "",
        f"Produced by `python3 bench/memory/bench_hook.py --write` on {time.strftime('%Y-%m-%d')}.",
        f"Machine: {rc.platform_name()}, {os.cpu_count()} CPUs, {rc.gb(mem['total'])} RAM, Python {platform.python_version()}, "
        f"{nprocs} processes running.",
        "",
        "## Latency",
        "",
        "In-process, timed with `time.perf_counter()`:",
        "",
        f"- common path, the entry point's check (a command that can't be heavy, e.g. `git status`): {common}",
        f"- heavy path, memory plentiful (`npx tsc --noEmit` through `decide()`: real process table read, lock, booking written): {heavy}",
        "",
        "As processes, the way Claude Code runs the hook (event on stdin):",
        "",
        *[f"- {what}: {s}" for what, s in proc],
        "",
        "The guard's own work on the common path is one regex. What a Bash call pays is almost all",
        "Python starting and importing the shared library. The heavy path's cost is mostly reading",
        "the process table to see which bookings' tool shells still run.",
        "",
        "## Double-spend",
        "",
        f"{args.sessions} processes call the hook logic for `npm run dev` at one shared start time (cost",
        "3 GB) with injected memory: 7 GB available, floor 2 GB. One fits; two don't. Each trial uses",
        f"a fresh booking folder; {args.trials} trials. Number of commands let through per trial:",
        "",
    ]
    for k, v in ds.items():
        lines.append(f"- {k}: {v}")
    lines += [
        "",
        "With bookings exactly one runs every time: the check and the booking happen under one file",
        "lock, so the second session sees the first one's 3 GB as spoken for. Without them every",
        f"session sees the same free 7 GB and all start, which would leave 7 - 3 x {args.sessions} = {7 - 3 * args.sessions} GB.",
    ]
    text = "\n".join(lines) + "\n"
    print(text)
    if args.write:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.md"), "w", encoding="utf-8") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
