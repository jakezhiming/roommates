#!/usr/bin/env python3
"""PreToolUse hook (Bash, Monitor): the fail-closed wrapper around the write rules.

Off by default (`[hooks] write-guard = true` turns it on). The rules engine (write_rules.py)
runs in a child process with a time budget; a crash, a syntax error, a bad rule or a run past
the budget answers `ask` instead of letting the command through. Claude Code treats a crashed
or timed-out hook as a non-blocking error and runs the command anyway, so hooks.json runs
write_guard.sh, which decides "is the guard on?" in plain sh and only then runs this file; if
this wrapper can't run or exits non-zero, the sh script exits 2 and the command is blocked. A
machine without a working python3 is therefore only blocked once the guard is turned on.

Keep this file tiny and stdlib-only: it must not import the shared library or the rules, so a
bug in either still ends in `ask`. It repeats the sh script's on/off checks (belt and braces).
`ROOMMATES_DISABLE=write-guard` turns it off cleanly.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True
NAME = "write-guard"
BUDGET_S = 8  # under the 10 s timeout hooks.json gives this hook
HERE = os.path.dirname(os.path.realpath(__file__))
BY_HAND = "Confirm it by hand."
# Could this line turn the guard on? Loose on purpose (see may_be_enabled).
ENABLED_LINE = re.compile(r"^[ \t]*(?:write|\\[uU]|[^#\s].*?(?:write|\\[uU])).*\btrue\b", re.M)


# Copies of roommates_common.CODEX_ASK and of event_harness()'s Codex test, since this file
# stands alone. Codex rejects `ask` and then runs the command, so under Codex an ask blocks.
CODEX_ASK = (
    "Codex can't ask the user from a hook, so roommates blocked this command instead. Don't retry it or "
    "work around it: show the user the exact command and why it needs their approval. If they agree, they "
    "can run it themselves by typing `!` and the command in Codex (hooks don't check those)."
)
codex = False


def from_codex(event_text: str) -> bool:
    """Did Codex send this event? Codex always sends `turn_id`; Grok Build, which also may,
    adds camelCase copies such as `sessionId`; Antigravity sends `conversationId`."""
    try:
        event = json.loads(event_text)
    except ValueError:
        return False
    if not isinstance(event, dict):
        return False
    return "turn_id" in event and not any(k in event for k in ("sessionId", "toolName", "conversationId", "toolCall"))


def ask(reason: str) -> None:
    out = {"hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": reason}
    if codex:
        out.update(permissionDecision="deny", permissionDecisionReason=f"{reason}\n{CODEX_ASK}")
    sys.stdout.write(json.dumps({"hookSpecificOutput": out}) + "\n")


def config_file() -> str:
    """Same lookup as roommates_common.config_path(), repeated here so this file stands alone."""
    if os.environ.get("ROOMMATES_CONFIG"):
        return os.path.abspath(os.path.expandvars(os.path.expanduser(os.environ["ROOMMATES_CONFIG"])))
    base = os.environ.get("XDG_CONFIG_HOME", "")
    base = base if os.path.isabs(base) else os.path.expanduser("~/.config")
    return os.path.join(base, "roommates", "config.toml")


def may_be_enabled(text: str) -> bool:
    """A cheap textual pre-check: could this config turn the guard on? It only says no when no
    line could: every way TOML can spell it (`[hooks]` + `write-guard = true`, dotted, quoted or
    escaped keys, `hooks = { write-guard = true }`) has, on one non-comment line, `write` or a
    backslash-u escape and later the word `true`. A false "maybe" costs one Python run; the rules engine
    makes the real decision from the parsed config. It also works when the file doesn't parse."""
    return ENABLED_LINE.search(text) is not None


def main() -> None:
    global codex
    off = {x.strip() for x in os.environ.get("ROOMMATES_DISABLE", "").split(",") if x.strip()}
    if "all" in off or NAME in off:
        return
    try:
        with open(config_file(), encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except FileNotFoundError:
        return  # no config: every hook at its default, and this one is off by default
    if not may_be_enabled(text):
        return
    event = sys.stdin.read()
    codex = from_codex(event)
    try:
        r = subprocess.run(
            [sys.executable, os.path.join(HERE, "write_rules.py")],
            input=event,
            capture_output=True,
            text=True,
            timeout=BUDGET_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        ask(f"roommates write guard: the rules took over {BUDGET_S}s, so this command was not checked. Confirm it by hand.")
        return
    if r.returncode != 0:
        last = (r.stderr.strip().splitlines() or ["no error output"])[-1][:300]
        ask(f"roommates write guard: the rules engine failed (exit {r.returncode}: {last}), so this command was not checked. {BY_HAND}")
        return
    out = r.stdout.strip()
    if not out:
        return
    try:
        decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"]
    except (ValueError, KeyError, TypeError):
        decision = None
    if decision not in ("ask", "deny"):
        ask("roommates write guard: the rules engine gave an answer it shouldn't, so this command was not checked. Confirm it by hand.")
        return
    sys.stdout.write(out + "\n")


if __name__ == "__main__":
    try:
        main()
    except BaseException as e:  # noqa: BLE001 - fail towards asking, never towards running
        if isinstance(e, SystemExit) and not e.code:
            raise
        ask(f"roommates write guard error ({type(e).__name__}: {e}); confirm this command by hand.")
    sys.exit(0)
