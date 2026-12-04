"""Shared by every test folder."""

import sys

import pytest

# Session ids other agent harnesses put in their shell commands. The tests stand in for Claude
# Code sessions, so when the suite itself runs inside Codex or Grok Build these would make the
# library think it is in that harness instead.
# CODEX_SANDBOX (macOS) would make every lease look unjudgeable (see rc.sandbox()).
OTHER_HARNESS_ENV = ("CODEX_SESSION_ID", "CODEX_THREAD_ID", "GROK_SESSION_ID", "CODEX_SANDBOX")


@pytest.fixture(autouse=True)
def _no_other_harness(monkeypatch):
    for k in OTHER_HARNESS_ENV:
        monkeypatch.delenv(k, raising=False)
    rc = sys.modules.get("roommates_common")
    if rc is not None and hasattr(rc, "_sandbox"):
        monkeypatch.setattr(rc, "_sandbox", [])  # the answer is cached per process
