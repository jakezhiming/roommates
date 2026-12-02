#!/usr/bin/env python3
"""SessionEnd hook: free the ending session's browser window.

Runs `browser-lock stop --session <id>` in the background and returns at once: SessionEnd hooks
get a short time budget, and closing a window over CDP can take a second. If the session crashes
instead of ending cleanly, the next `browser-lock lock` from any session sweeps its lease.
Kill switch: `[hooks] browser-session-end = false` or ROOMMATES_DISABLE=browser-session-end.
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import roommates_common as rc  # noqa: E402

NAME = "browser-session-end"
LOCK_CLI = os.path.join(HERE, "..", "bin", "browser-lock")


def decide(event: dict, cfg: dict) -> list | None:
    """The command to run for this event, or None. Only acts when this session holds a lease."""
    sid = event.get("session_id")
    if not isinstance(sid, str) or not sid:
        return None
    key = rc.session_key(sid)
    if key == "manual" or not os.path.exists(rc.Leases("browser").path(key)):
        return None
    return [sys.executable or "python3", LOCK_CLI, "stop", "--session", sid]


def main(event: dict, cfg: dict) -> None:
    cmd = decide(event, cfg)
    if not cmd:
        return
    log = open(os.path.join(rc.cache_dir(), "browser-session-end.log"), "ab")  # noqa: SIM115 - handed to the child
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    rc.log("hooks", f"{NAME}: stopping the browser lease of session {rc.session_key(event['session_id'])}")


if __name__ == "__main__":
    rc.run_hook(NAME, main)
