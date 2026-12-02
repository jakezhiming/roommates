#!/usr/bin/env python3
"""The write guard's rules engine. write_guard.py runs it in a child process; don't wire it into
hooks.json directly (on its own it would fail open on a crash).

Rules come only from the user config:

    [[guards.write.rules]]
    match = '\\bgit\\s+push\\b[^;&|]*\\b(main|master)\\b'   # regex over the command text
    unless = '--dry-run'                                    # optional: a match exempts the command
    decision = "ask"                                        # ask | deny
    reason = "pushes to the default branch"

The text matched is the command as written (heredoc bodies included) plus the contents of
files fed to its stdin (`psql < drop.sql`, `cat drop.sql | psql`). Deny beats ask. No rule, no
prompt: reads stay unprompted.

Try a command against your rules without running it:

    echo '{"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}' | python3 write_rules.py
"""

from __future__ import annotations

import os
import re
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)
import roommates_common as rc  # noqa: E402

NAME = "write-guard"
DECISIONS = ("ask", "deny")
FEED_MAX_BYTES = 256 * 1024
FEED_MAX_FILES = 8


class RuleError(ValueError):
    pass


class Rule:
    __slots__ = ("n", "match", "unless", "decision", "reason")

    def __init__(self, n: int, match, unless, decision: str, reason: str):
        self.n, self.match, self.unless, self.decision, self.reason = n, match, unless, decision, reason


def _compile(n: int, key: str, value) -> re.Pattern:
    if not isinstance(value, str) or not value:
        raise RuleError(f"rule {n}: `{key}` must be a non-empty string")
    try:
        return re.compile(value)
    except re.error as e:
        raise RuleError(f"rule {n}: bad `{key}` regex {value!r}: {e}") from None


def load_rules(cfg: dict) -> list:
    """The rules in `[[guards.write.rules]]`, compiled. Raises RuleError naming the first bad one
    (numbered from 1, in file order)."""
    raw = rc.get(cfg, "guards.write.rules", [])
    if not isinstance(raw, list):
        raise RuleError("`guards.write.rules` must be an array of tables ([[guards.write.rules]])")
    rules = []
    for n, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            raise RuleError(f"rule {n}: must be a table")
        unknown = set(r) - {"match", "unless", "decision", "reason"}
        if unknown:
            raise RuleError(f"rule {n}: unknown key(s) {', '.join(sorted(unknown))}")
        match = _compile(n, "match", r.get("match"))
        unless = _compile(n, "unless", r["unless"]) if "unless" in r else None
        decision = r.get("decision", "ask")
        if decision not in DECISIONS:
            raise RuleError(f'rule {n}: `decision` must be "ask" or "deny", not {decision!r}')
        reason = r.get("reason", "")
        if not isinstance(reason, str):
            raise RuleError(f"rule {n}: `reason` must be a string")
        rules.append(Rule(n, match, unless, decision, reason or f"matches rule {n} ({match.pattern})"))
    return rules


def fed_files(cmd: str) -> list:
    """Paths whose contents go to a command's stdin: `< file` and `cat file ... |`."""
    import shell_lex as sl

    out = []
    for c in sl.commands(cmd):
        for op, w in c.redirects:
            if op == "<" and not w.dynamic:
                out.append(w.text)
        argv = c.argv
        if c.sep == "|" and argv and os.path.basename(argv[0]) == "cat":
            out += [w.text for w in c.words[1:] if not w.dynamic and not w.text.startswith("-")]
    return out


def command_text(cmd: str, cwd: str = "") -> str:
    """The text rules match: the command, then each file fed to stdin. Reading those files is a
    best effort: anything odd (a lexer surprise, a missing file, a FIFO) is skipped, and the
    command text alone is still checked."""
    parts = [cmd]
    try:
        paths = fed_files(cmd)
    except Exception:  # noqa: BLE001 - the extra text is optional
        paths = []
    for p in paths[:FEED_MAX_FILES]:
        full = os.path.realpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(p)))
        if full.startswith(("/dev/", "/proc/")):
            continue  # /dev/stdin and friends: not a script, and reading could consume or block
        try:
            if os.path.isfile(full):
                with open(full, "rb") as fh:
                    parts.append(fh.read(FEED_MAX_BYTES).decode("utf-8", "replace"))
        except OSError:
            continue
    return "\n".join(parts)


def decide(event: dict, rules: list) -> tuple | None:
    """("ask" | "deny", reason) for this tool call, or None when no rule applies."""
    if event.get("tool_name") not in ("Bash", "Monitor"):
        return None
    cmd = (event.get("tool_input") or {}).get("command")
    if not isinstance(cmd, str) or not cmd.strip() or not rules:
        return None
    text = command_text(cmd, str(event.get("cwd") or ""))
    hits = [r for r in rules if r.match.search(text) and not (r.unless and r.unless.search(text))]
    if not hits:
        return None
    denies = [r for r in hits if r.decision == "deny"]
    chosen = denies or hits
    reasons = "; ".join(dict.fromkeys(r.reason for r in chosen))
    return chosen[0].decision, f"roommates write guard: {reasons}"


def main() -> None:
    event = rc.read_event()
    try:
        cfg = rc.load_config()
    except (rc.TomlError, OSError, UnicodeDecodeError) as e:
        from write_guard import may_be_enabled

        try:
            with open(rc.config_path(), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            text = "write-guard = true"  # can't tell: assume it's on
        if may_be_enabled(text):
            rc.ask(f"roommates write guard: the config file has an error ({e}), so this command was not checked. Confirm it by hand.")
        return
    if not rc.hook_enabled(NAME, cfg):
        return
    try:
        rules = load_rules(cfg)
    except RuleError as e:
        rc.ask(f"roommates write guard: config problem ({e}), so this command was not checked. Confirm it by hand.")
        return
    result = decide(event, rules)
    if result is None:
        return
    decision, reason = result
    if decision == "deny":
        rc.deny(reason)
    else:
        rc.ask(reason)


if __name__ == "__main__":
    main()
