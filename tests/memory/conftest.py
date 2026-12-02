"""Isolate every roommates-memory test: temp HOME, XDG dirs, config and Claude Code folder.

Nothing in these tests reads or signals real processes: every test passes fakes in.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memfakes  # noqa: E402,F401  (puts the plugin on sys.path)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Point every path roommates or Claude Code could touch at a temp dir."""
    for var in ("HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        d = tmp_path / var.lower()
        d.mkdir()
        monkeypatch.setenv(var, str(d))
    monkeypatch.setenv("ROOMMATES_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    for var in ("ROOMMATES_DISABLE", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "claude" / "sessions").mkdir(parents=True)
    return tmp_path
