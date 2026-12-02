#!/usr/bin/env python3
"""UserPromptSubmit hook: once the session's context passes a size, and again every step after
that, remind the agent to offer a handoff to a fresh session if the new message starts a new
phase of work. Every model step re-reads the whole context, so a long session makes every later
turn slower and dearer.

The context size is the last main-thread usage record in the transcript (input + cache read +
cache creation tokens), read from the file's tail only. Records from helper agents are skipped.
State (the last threshold nudged) lives in ~/.local/state/roommates/context-nudge/<session>.

Fails open: any error prints nothing and exits 0.
"""

from __future__ import annotations

import os
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)
import roommates_common as rc  # noqa: E402
import transcript_tail  # noqa: E402

NAME = "context-nudge"
FIRST_TOKENS = 250_000
STEP_TOKENS = 100_000
KEEP_DAYS = 14


def threshold(cfg: dict, key: str, default: int) -> int:
    v = rc.get(cfg, "guards.context." + key)
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else default


def level_for(ctx: int, first: int, step: int) -> int:
    """The highest threshold `ctx` has reached: 0 below `first`, then first, first+step, ..."""
    return 0 if ctx < first else first + (ctx - first) // step * step


def prune(d: str, max_age_s: float = KEEP_DAYS * 86400) -> None:
    """Drop state files of sessions not seen for a while (one tiny file per session)."""
    now = time.time()
    for f in os.listdir(d):
        p = os.path.join(d, f)
        try:
            if not f.startswith(".") and now - os.path.getmtime(p) > max_age_s:
                os.unlink(p)
        except OSError:
            pass


def decide(event: dict, cfg: dict, root: str | None = None) -> str | None:
    """The note to add to Claude's context, or None to stay silent."""
    last = transcript_tail.last_main_usage(event.get("transcript_path") or "")
    if not last:
        return None
    ctx = last["context"]
    level = level_for(ctx, threshold(cfg, "first_tokens", FIRST_TOKENS), threshold(cfg, "step_tokens", STEP_TOKENS))
    path = os.path.join(root or rc.state_dir(NAME), rc.session_key(str(event.get("session_id") or "")))
    try:
        with open(path, encoding="utf-8") as fh:
            done = int(fh.read().strip() or 0)
    except (OSError, ValueError):
        done = 0
    if level == done:
        return None
    rc.atomic_write(path, str(level))
    prune(os.path.dirname(path))
    if level < done:  # the context shrank (a compaction): start counting again
        return None
    return (
        f"Context is now about {ctx // 1000}k tokens, and every step re-reads all of it. If this message "
        "starts a new phase or a separate piece of work (building once a decision is settled, follow-ups "
        "after a PR is open, a new topic), offer to hand it off to a fresh session first: write a short "
        "handoff prompt (or use a handoff skill if one is installed) and ask whether to continue there or "
        "here. Skip this for a quick ask, or one that needs most of this conversation."
    )


def main(event: dict, cfg: dict) -> None:
    note = decide(event, cfg)
    if note:
        rc.add_context(note)


if __name__ == "__main__":
    rc.run_hook(NAME, main)
