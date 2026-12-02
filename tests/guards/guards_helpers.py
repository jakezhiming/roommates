"""Helpers for the roommates-guards tests: every test gets a temp HOME, temp XDG dirs and its own
config file (the `env` fixture in conftest.py), so nothing touches the real ~/.config or
~/.local/state."""

from __future__ import annotations

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates-guards")
HOOKS = os.path.join(PLUGIN, "hooks")
sys.path.insert(0, HOOKS)
sys.path.insert(0, os.path.join(PLUGIN, "lib"))


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.config = tmp_path / "config" / "roommates" / "config.toml"
        self.config.parent.mkdir(parents=True)
        self.vars = {
            "HOME": str(tmp_path / "home"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "ROOMMATES_CONFIG": str(self.config),
        }
        os.makedirs(self.vars["HOME"])

    def write_config(self, text: str) -> None:
        self.config.write_text(text, encoding="utf-8")

    def subprocess_env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if k != "ROOMMATES_DISABLE" and not k.startswith("CLAUDE")}
        env.update(self.vars)
        env.update(extra)
        return env

    def run(self, script: str, stdin, plugin_dir: str = PLUGIN, **extra) -> subprocess.CompletedProcess:
        """Run a hook script the way Claude Code does: JSON on stdin, decision on stdout."""
        data = stdin if isinstance(stdin, str) else json.dumps(stdin)
        return subprocess.run(
            [sys.executable, os.path.join(plugin_dir, "hooks", script)],
            input=data,
            capture_output=True,
            text=True,
            env=self.subprocess_env(**extra),
            timeout=60,
        )


def decision(stdout: str):
    """(permissionDecision, reason) from a PreToolUse hook's stdout, or None when silent."""
    if not stdout.strip():
        return None
    o = json.loads(stdout)["hookSpecificOutput"]
    return o.get("permissionDecision"), o.get("permissionDecisionReason", "")
