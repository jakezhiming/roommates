#!/usr/bin/env python3
"""PreToolUse hook (Bash): heavy-cmd-guard. Caps jest/vitest workers, denies process fan-outs,
holds heavy commands until RAM allows them and books the memory they will use.

This file is only the entry point: one regex decides whether the command could be heavy at all
(most commands, `git status`, `ls`, `cat`, can't), and only then is the logic in
mem/heavy_guard.py loaded. That keeps the common path at the cost of starting Python.

Fails open on any error (`rc.run_hook`, and `|| true` in hooks.json). Kill switch:
`[hooks] heavy-cmd-guard = false` or `ROOMMATES_DISABLE=heavy-cmd-guard`.
"""

from __future__ import annotations

import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "lib"))
import roommates_common as rc  # noqa: E402

NAME = "heavy-cmd-guard"

# Every word any rule in heavy_guard looks for. A command with none of them can't be capped,
# denied or held; `&` covers backgrounded fan-outs.
QUICK = re.compile(
    r"jest|vitest|test|&|xargs|parallel|tsc|tsgo|mypy|pyright|build|dev|start|serve|pytest|playwright|cypress|vite|next"
    r"|cargo|go\s|docker|webpack|gradle|mvn|tsup|esbuild|rollup|nuxt|astro|remix|preview"
)


def might_be_heavy(event: dict, cfg: dict) -> bool:
    """False for anything the guard can't act on: not Bash, no command, or a command with none
    of the words its rules (built-in or `[[memory.heavy]]`) look for."""
    if event.get("tool_name") not in ("Bash", "Monitor"):
        return False
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return False
    if QUICK.search(command):
        return True
    for rule in rc.get(cfg, "memory.heavy", []) or []:
        try:
            if isinstance(rule, dict) and re.search(rule.get("match", "(?!)"), command):
                return True
        except (re.error, TypeError):
            continue
    return False


def hook(event: dict, cfg: dict) -> None:
    if not might_be_heavy(event, cfg):
        return
    sys.path.insert(0, os.path.join(_HERE, "..", "mem"))
    import heavy_guard

    out = heavy_guard.decide(event, cfg)
    if out:
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    rc.run_hook(NAME, hook)
