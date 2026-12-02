from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from guards_helpers import Env  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Temp HOME, XDG dirs and config file, set for this process and for hooks it runs."""
    e = Env(tmp_path)
    for k, v in e.vars.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ROOMMATES_DISABLE", raising=False)
    return e
