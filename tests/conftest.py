"""Shared by every test folder."""

import pytest

# Session ids other agent harnesses put in their shell commands. The tests stand in for Claude
# Code sessions, so when the suite itself runs inside Codex or Grok Build these would make the
# library think it is in that harness instead.
OTHER_HARNESS_ENV = ("CODEX_SESSION_ID", "CODEX_THREAD_ID", "GROK_SESSION_ID")


@pytest.fixture(autouse=True)
def _no_other_harness(monkeypatch):
    for k in OTHER_HARNESS_ENV:
        monkeypatch.delenv(k, raising=False)
