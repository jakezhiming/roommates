#!/usr/bin/env python3
"""Checks for roommates-sessions. One line per check: `ok|warn|fail <check>: <detail>`.
Exits 1 if any check fails. Run with `python3 doctor.py` (or through `roommates doctor`)."""

from __future__ import annotations

import glob
import importlib.machinery
import importlib.util
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
import roommates_common as rc  # noqa: E402

TIMER = "roommates-worktree-sweep"  # the systemd unit name
LAUNCHD_LABEL = "dev.roommates.worktree-sweep"  # the label the core plugin gives its launchd agent
MIN_GIT = (2, 17)  # `git worktree remove`
STALE_BUDGET = 4.0  # seconds for the stale-worktree check; `roommates doctor` stops a doctor at 10
STALE_LISTED = 8  # stale worktrees named on the line; worktree-sweep --dry-run lists them all


def _load_bin(name: str):
    loader = importlib.machinery.SourceFileLoader("sessions_doctor_" + name.replace("-", "_"), os.path.join(HERE, "bin", name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _run(cmd: list, timeout: float = 2) -> tuple:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return r.returncode, (r.stdout + r.stderr).strip()


def check_python() -> tuple:
    v = sys.version_info
    return ("ok" if v >= (3, 9) else "fail"), "python", f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 9) else " (needs 3.9+)")


def check_git() -> tuple:
    if not rc.which("git"):
        return "fail", "git", "not found on PATH (every tool here needs it)"
    _, out = _run(["git", "--version"])
    m = re.search(r"(\d+)\.(\d+)", out)
    if not m:
        return "warn", "git", f"can't read the version from {out!r}"
    ver = (int(m.group(1)), int(m.group(2)))
    if ver < MIN_GIT:
        return "fail", "git", f"{m.group(0)} is too old for `git worktree remove` (needs 2.17+)"
    return "ok", "git", m.group(0)


def check_config(cfg: dict) -> list:
    s = rc.get(cfg, "sessions", {})
    if not isinstance(s, dict):
        return [("fail", "config", "[sessions] must be a table")]
    out = []

    def is_num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    rules = {
        "worktree_roots": (lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v), "a list of directories"),
        "worktree_globs": (lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v), "a list of glob patterns"),
        "worktree_dir": (
            lambda v: isinstance(v, str) and v and not os.path.isabs(v) and ".." not in v.split("/"),
            "a path inside the repo",
        ),
        "sweep_min_age_minutes": (lambda v: is_num(v) and v >= 0, "a number of minutes, 0 or more"),
        "stale_dirty_days": (lambda v: is_num(v) and v >= 0, "a number of days, 0 or more (0: off)"),
        "digest_max_chars": (lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 2000, "a whole number, 2000 or more"),
        "move_skip_ignored": (
            lambda v: isinstance(v, list) and all(isinstance(x, str) and x and "/" not in x for x in v),
            "a list of directory names",
        ),
    }
    for key, (valid, what) in rules.items():
        if key in s and not valid(s[key]):
            out.append(("fail", "config", f"[sessions] {key} must be {what}, got {s[key]!r}"))
    known = set(rules)
    for key in sorted(set(s) - known):
        out.append(("warn", "config", f"[sessions] {key} is not a setting this plugin reads"))
    return out or [("ok", "config", "[sessions] is valid" if s else "no [sessions] table; defaults apply")]


def check_roots(cfg: dict) -> tuple:
    roots = rc.get(cfg, "sessions.worktree_roots", [])
    if not isinstance(roots, list) or not roots:
        return "warn", "worktree-roots", 'empty, so worktree-sweep does nothing; set [sessions] worktree_roots = ["~/code"]'
    missing = [r for r in roots if isinstance(r, str) and not os.path.isdir(rc.expand(r))]
    if missing:
        return "warn", "worktree-roots", f"not a directory: {', '.join(missing)}"
    return "ok", "worktree-roots", ", ".join(roots)


def check_stale(cfg: dict, budget: float = STALE_BUDGET) -> tuple:
    """Worktrees in scope of the sweep whose uncommitted changes nobody touched for
    `stale_dirty_days`: the sweep keeps them forever, so someone has to look."""
    ws = _load_bin("worktree-sweep")
    try:
        roots, globs, _, days = ws.settings(cfg)
    except ValueError:
        return "ok", "stale-worktrees", "not checked: fix [sessions] first"
    if not days:
        return "ok", "stale-worktrees", "off ([sessions] stale_dirty_days = 0)"
    if not roots:
        return "ok", "stale-worktrees", "not checked: worktree_roots is empty"
    if not rc.which("git"):
        return "ok", "stale-worktrees", "not checked: git not found"
    try:
        found, checked, total = ws.stale_worktrees(ws.find_repos(roots), globs, days, deadline=time.monotonic() + budget)
    except Exception as e:  # a doctor reports, it doesn't crash
        return "warn", "stale-worktrees", f"couldn't check: {type(e).__name__}: {e}"
    partial = f" (checked {checked} of {total} in {budget:g} s; worktree-sweep --dry-run checks all)" if checked < total else ""
    if not found:
        return "ok", "stale-worktrees", f"none with uncommitted changes untouched for {days:g}+ days among {checked} worktree(s){partial}"
    found.sort(key=lambda f: -f[2])
    shown = ", ".join(f"{rc.contract_home(p)} ({n} paths, {ws.fmt_age(age)})" for p, n, age in found[:STALE_LISTED])
    more = f" and {len(found) - STALE_LISTED} more" if len(found) > STALE_LISTED else ""
    return (
        "warn",
        "stale-worktrees",
        f"uncommitted changes untouched for {days:g}+ days in {shown}{more}{partial}. "
        "The sweep never removes uncommitted work: look at each, then commit it or remove the worktree yourself",
    )


def check_clipboard() -> tuple:
    hs = _load_bin("handoff-save")
    cmd = hs.clipboard_command(rc.platform_name(), dict(os.environ))
    if cmd:
        return "ok", "clipboard", f"{cmd[0]} (handoff-save copies prompts with it)"
    return "warn", "clipboard", "no pbcopy, clip.exe, wl-copy, xclip or xsel usable here; handoff-save still saves to a file"


def check_transcripts() -> tuple:
    cdir = rc.claude_config_dir()
    found = glob.glob(os.path.join(cdir, "projects", "*", "*.jsonl"))
    if not found:
        return "warn", "transcripts", f"none under {cdir}/projects; session-digest has nothing to read (set CLAUDE_CONFIG_DIR?)"
    return "ok", "transcripts", f"{len(found)} under {cdir}/projects"


def check_timer() -> tuple:
    p = rc.platform_name()
    if p in ("linux", "wsl") and rc.which("systemctl"):
        code, out = _run(["systemctl", "--user", "is-enabled", TIMER + ".timer"])
        if code is None or code != 0 and ("not-found" in out or "No such file" in out or "Failed to connect" in out or not out):
            return "ok", "sweep-timer", "not installed (optional: `roommates services install worktree-sweep`)"
        _, active = _run(["systemctl", "--user", "is-active", TIMER + ".timer"])
        if active == "active":
            return "ok", "sweep-timer", f"{TIMER}.timer is active"
        return "warn", "sweep-timer", f"{TIMER}.timer is installed but {active or 'not active'}"
    if p == "macos" and rc.which("launchctl"):
        code, out = _run(["launchctl", "list"])
        if code == 0 and re.search(r"\s" + re.escape(LAUNCHD_LABEL) + r"$", out, re.M):
            return "ok", "sweep-timer", f"launchd agent {LAUNCHD_LABEL} is loaded"
        return "ok", "sweep-timer", "not loaded (optional: `roommates services install worktree-sweep`)"
    return "ok", "sweep-timer", "no service manager found; run worktree-sweep by hand"


def main() -> int:
    try:
        cfg = rc.load_config()
        results = [check_python(), check_git()] + check_config(cfg)
    except rc.TomlError as e:
        cfg = {}
        results = [check_python(), check_git(), ("fail", "config", f"{rc.config_path()}: {e}")]
    results += [check_roots(cfg), check_stale(cfg), check_clipboard(), check_transcripts(), check_timer()]
    for level, name, detail in results:
        print(f"{level} {name}: {detail}")
    return 1 if any(r[0] == "fail" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
