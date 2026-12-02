"""context-nudge: past a context size, and every step after, remind about handoffs."""

from __future__ import annotations

import json

import context_nudge as cn
import pytest
import transcript_tail as tt


def rec(ctx, sidechain=False, model="claude-test", kind="assistant"):
    usage = {"input_tokens": 3, "cache_read_input_tokens": ctx - 3 - 1000 if ctx else 0, "cache_creation_input_tokens": 1000 if ctx else 0}
    if not ctx:
        usage = {"input_tokens": 0, "output_tokens": 0}
    return {"type": kind, "isSidechain": sidechain, "message": {"model": model, "usage": usage, "content": []}}


class Session:
    def __init__(self, tmp_path, cfg=None):
        self.t = tmp_path / "transcript.jsonl"
        self.t.write_text("")
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.cfg = cfg or {}

    def add(self, *records):
        with self.t.open("a") as fh:
            for r in records:
                fh.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

    def prompt(self):
        ev = {"session_id": "sess-1", "transcript_path": str(self.t), "prompt": "next"}
        return cn.decide(ev, self.cfg, root=str(self.state))


def test_thresholds_and_steps(tmp_path):
    s = Session(tmp_path)
    s.add(rec(120_000))
    assert s.prompt() is None
    s.add(rec(251_000))
    note = s.prompt()
    assert note and "about 251k tokens" in note and "hand it off" in note
    assert s.prompt() is None  # same level: silent
    s.add(rec(340_000))
    assert s.prompt() is None  # still under first + step
    s.add(rec(352_000))
    assert s.prompt()
    s.add(rec(700_000))  # jumps several steps: one note, not several
    assert s.prompt() and s.prompt() is None


def test_compaction_resets(tmp_path):
    s = Session(tmp_path)
    s.add(rec(260_000))
    assert s.prompt()
    s.add(rec(40_000))  # after a compaction
    assert s.prompt() is None
    s.add(rec(255_000))
    assert s.prompt()


def test_sidechain_and_zero_usage_records_are_ignored(tmp_path):
    s = Session(tmp_path)
    s.add(rec(100_000), rec(400_000, sidechain=True), rec(0), {"type": "user", "message": {"usage": {"input_tokens": 999_999}}})
    assert s.prompt() is None
    assert tt.last_main_usage(str(s.t))["context"] == 100_000


def test_custom_thresholds(tmp_path):
    s = Session(tmp_path, {"guards": {"context": {"first_tokens": 50_000, "step_tokens": 10_000}}})
    s.add(rec(55_000))
    assert s.prompt()
    s.add(rec(61_000))
    assert s.prompt()


@pytest.mark.parametrize("bad", [0, -5, "lots", True, None])
def test_bad_thresholds_fall_back(bad):
    assert cn.threshold({"guards": {"context": {"first_tokens": bad}}}, "first_tokens", 250_000) == 250_000


def test_level_for():
    assert [cn.level_for(x, 100, 50) for x in (0, 99, 100, 149, 150, 260)] == [0, 0, 100, 100, 150, 250]


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["not json", "{", "[]", '"str"'],
        ['{"type": "assistant", "message": "x", "usage": 1}'],
        ['{"type": "assistant", "message": {"usage": {"input_tokens": "many"}}}'],
        ['{"type": "assistant", "message": {"usage": [1, 2]}}'],
    ],
)
def test_garbage_transcripts_are_silent(tmp_path, lines):
    s = Session(tmp_path)
    s.add(*lines)
    assert s.prompt() is None


def test_binary_and_missing_transcripts_are_silent(tmp_path):
    s = Session(tmp_path)
    s.t.write_bytes(b"\x00\xff\xfe" * 1000 + b'"usage"\n')
    assert s.prompt() is None
    assert cn.decide({"session_id": "x", "transcript_path": str(tmp_path / "nope")}, {}, root=str(s.state)) is None
    assert cn.decide({"session_id": "x"}, {}, root=str(s.state)) is None
    assert cn.decide({"transcript_path": 5}, {}, root=str(s.state)) is None


def test_only_the_tail_is_read(tmp_path):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps(rec(300_000)) + "\n" + ("x" * 5000 + "\n") * 10)
    assert tt.last_main_usage(str(t), tail_bytes=10_000) is None
    assert tt.last_main_usage(str(t), tail_bytes=100_000)["context"] == 300_000


def test_old_state_is_pruned(tmp_path):
    s = Session(tmp_path)
    old = s.state / "oldsess"
    old.write_text("250000")
    import os

    os.utime(str(old), (0, 0))
    s.add(rec(260_000))
    s.prompt()
    assert not old.exists() and (s.state / "sess-1").exists()


def test_hook_end_to_end(env, tmp_path):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps(rec(260_000)) + "\n")
    ev = {"hook_event_name": "UserPromptSubmit", "session_id": "abc", "transcript_path": str(t), "prompt": "hi"}
    r = env.run("context_nudge.py", ev)
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert r.returncode == 0 and out["hookEventName"] == "UserPromptSubmit" and "260k" in out["additionalContext"]
    assert env.run("context_nudge.py", ev).stdout == ""


@pytest.mark.parametrize("stdin", ["", "nope", "[]", '{"transcript_path": ["x"]}'])
def test_fails_open(env, stdin):
    r = env.run("context_nudge.py", stdin)
    assert r.returncode == 0 and r.stdout == ""


def test_kill_switch(env, tmp_path):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps(rec(260_000)) + "\n")
    ev = {"session_id": "abc", "transcript_path": str(t)}
    assert env.run("context_nudge.py", ev, ROOMMATES_DISABLE="context-nudge").stdout == ""
    env.write_config("[hooks]\ncontext-nudge = false\n")
    assert env.run("context_nudge.py", ev).stdout == ""
