"""Fakes and helpers for roommates-memory tests (imported by the tests and conftest.py)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates-memory")
for _p in ("lib", "mem", "hooks"):
    if os.path.join(PLUGIN, _p) not in sys.path:
        sys.path.insert(0, os.path.join(PLUGIN, _p))

GB = 1024**3


def load_bin(name: str):
    """Import an extensionless CLI from the plugin's bin/ as a module."""
    path = os.path.join(PLUGIN, "bin", name)
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def shell_cmd(command: str) -> str:
    """A Bash tool shell's command line, as Claude Code builds it."""
    quoted = command.replace("'", "'\"'\"'")
    return (
        "/bin/bash -c source /opt/demo/.claude/shell-snapshots/snapshot-bash-1-abc.sh 2>/dev/null || true && "
        f"eval '{quoted}' < /dev/null && pwd -P >| /tmp/claude-cwd"
    )


def proc(ppid: int, cmd: str, sid: int = 1, rss_gb: float = 0.0, start: str = "100", comm: str | None = None) -> dict:
    return {
        "ppid": ppid,
        "sid": sid,
        "start": start,
        "comm": comm or os.path.basename(cmd.split(" ", 1)[0]),
        "cmd": cmd,
        "rss": int(rss_gb * GB),
    }


def mem(available_gb: float, total_gb: float = 16.0, swap_free_gb: float = 0.0) -> dict:
    swap = int(swap_free_gb * GB)
    return {"total": int(total_gb * GB), "available": int(available_gb * GB), "swap_total": swap, "swap_free": swap}
