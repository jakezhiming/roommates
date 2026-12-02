"""agent-model-nudge: read-only helpers on the expensive model are denied once."""

from __future__ import annotations

import json
import os

import agent_model_nudge as n
import pytest
from guards_helpers import decision

READ_RE = n.word_regex(n.DEFAULTS["read_words"])
WRITE_RE = n.word_regex(n.DEFAULTS["write_words"])

READ_ONLY = [
    "Audit the login flow",
    "Check the export job ran",
    "Day-after checks for the billing page",
    "Re-read the cache design notes",
    "Label 300 support tickets",
    "Research licence terms for the icon set",
    "Sweep for unused feature flags",
    "Summarise yesterday's error logs",
    "Verify the backup restored",
    "Investigate slow search queries",
    "Trace where the session cookie is set",
    "Find where retries are configured",
    "Login fix check",
    "Look up the rate limits",
    "Compare two config files",
]
WRITES = [
    "Fix the login redirect",
    "Implement CSV export",
    "Add retries to the uploader",
    "Refactor the cache layer",
    "Write tests for the parser",
    "Remove the old feature flag",
    "Migrate settings to TOML",
    "Address review comments",
    "Self-review the diff",
    "Fix failing check",
    "Update the docs and check links",
    "Deploy the preview build",
    "",
]


@pytest.mark.parametrize("desc", READ_ONLY)
def test_reads_as_read_only(desc):
    assert n.readonly(desc, READ_RE, WRITE_RE)


@pytest.mark.parametrize("desc", WRITES)
def test_reads_as_writing(desc):
    assert not n.readonly(desc, READ_RE, WRITE_RE)


def call(**ti):
    base = {"description": "Audit the login flow", "prompt": "Read the login code and list problems."}
    base.update(ti)
    return {"tool_name": "Agent", "session_id": "sess-1", "tool_input": base}


def test_denies_once_then_passes_on_identical_resend(tmp_path):
    r1 = n.decide(call(), {}, now=1000.0, root=str(tmp_path))
    assert r1 and 'model: "sonnet"' in r1 and "Audit the login flow" in r1 and "30 minutes" in r1
    assert n.decide(call(), {}, now=1010.0, root=str(tmp_path)) is None
    assert n.decide(call(), {}, now=1020.0, root=str(tmp_path)) is None  # still inside the window


def test_changed_call_or_other_session_is_denied_again(tmp_path):
    assert n.decide(call(), {}, now=1000.0, root=str(tmp_path))
    assert n.decide(call(prompt="Different prompt"), {}, now=1001.0, root=str(tmp_path))
    other = dict(call(), session_id="sess-2")
    assert n.decide(other, {}, now=1002.0, root=str(tmp_path))


def test_window_expiry(tmp_path):
    assert n.decide(call(), {}, now=1000.0, root=str(tmp_path))
    assert n.decide(call(), {}, now=1000.0 + 30 * 60 + 1, root=str(tmp_path))
    cfg = {"guards": {"agent_model": {"window_minutes": 5}}}
    assert n.decide(call(description="Check exports"), cfg, now=5000.0, root=str(tmp_path))
    assert n.decide(call(description="Check exports"), cfg, now=5000.0 + 5 * 60 + 1, root=str(tmp_path))


def test_state_is_pruned(tmp_path):
    n.decide(call(), {}, now=1000.0, root=str(tmp_path))
    stale = tmp_path / "oldsess.json"
    stale.write_text("{}")
    os.utime(stale, (0, 0))
    n.decide(call(description="Check exports"), {}, now=1000.0 + 31 * 60, root=str(tmp_path))
    assert not stale.exists()
    entries = json.loads((tmp_path / "sess-1.json").read_text())
    assert len(entries) == 1  # the 1000.0 entry fell out of the window


@pytest.mark.parametrize(
    "extra",
    [
        {"model": "sonnet"},
        {"model": "haiku"},
        {"subagent_type": "Explore"},
        {"subagent_type": "fork"},
        {"description": "Fix the login redirect"},
    ],
)
def test_passes(tmp_path, extra):
    assert n.decide(call(**extra), {}, now=1.0, root=str(tmp_path)) is None


@pytest.mark.parametrize(
    "extra", [{"model": "opus"}, {"model": "fable"}, {"subagent_type": "general-purpose"}, {"model": "inherit"}, {"description": ""}]
)
def test_gated(tmp_path, extra):
    # an empty description falls back to the prompt's first line ("Read the login code ...")
    assert n.decide(call(**extra), {}, now=1.0, root=str(tmp_path))


def test_older_task_tool_name_and_other_tools(tmp_path):
    assert n.decide(dict(call(), tool_name="Task"), {}, now=1.0, root=str(tmp_path))
    assert n.decide(dict(call(), tool_name="Bash"), {}, now=1.0, root=str(tmp_path)) is None
    assert n.decide({"tool_name": "Agent", "tool_input": "x"}, {}, now=1.0, root=str(tmp_path)) is None


def write_transcript(path, model):
    rec = {"type": "assistant", "message": {"model": model, "usage": {"input_tokens": 10, "cache_read_input_tokens": 5000}}}
    path.write_text(json.dumps(rec) + "\n")


def test_session_model_from_transcript(tmp_path):
    t = tmp_path / "t.jsonl"
    write_transcript(t, "claude-sonnet-x")
    ev = dict(call(), transcript_path=str(t))
    assert n.decide(ev, {}, now=1.0, root=str(tmp_path)) is None  # inherits a cheap model: nothing to save
    write_transcript(t, "claude-opus-x")
    r = n.decide(ev, {}, now=2.0, root=str(tmp_path))
    assert r and "claude-opus-x" in r


def test_config_overrides(tmp_path):
    cfg = {
        "guards": {
            "agent_model": {
                "expensive_models": ["big"],
                "cheap_model": "small",
                "gated_types": ["helper"],
                "read_words": ["ponder"],
                "write_words": ["build"],
            }
        }
    }
    ev = call(model="big-2", subagent_type="helper", description="Ponder the logs")
    r = n.decide(ev, cfg, now=1.0, root=str(tmp_path))
    assert r and 'model: "small"' in r
    assert n.decide(call(model="opus", subagent_type="helper", description="Ponder"), cfg, now=1.0, root=str(tmp_path)) is None
    assert n.decide(call(model="big", subagent_type="helper", description="Audit logs"), cfg, now=1.0, root=str(tmp_path)) is None


def test_bad_config_values_fall_back_to_defaults(tmp_path):
    cfg = {"guards": {"agent_model": {"window_minutes": "soon", "cheap_model": 3, "read_words": "check", "expensive_models": True}}}
    r = n.decide(call(), cfg, now=1.0, root=str(tmp_path))
    assert r and 'model: "sonnet"' in r and "30 minutes" in r


def test_hook_end_to_end(env):
    r1 = env.run("agent_model_nudge.py", call())
    assert decision(r1.stdout)[0] == "deny"
    r2 = env.run("agent_model_nudge.py", call())
    assert r2.returncode == 0 and r2.stdout == ""
    assert os.listdir(os.path.join(env.vars["XDG_STATE_HOME"], "roommates", "agent-model-nudge"))


@pytest.mark.parametrize("stdin", ["", "{", "null", '{"tool_name": "Agent", "tool_input": [1]}'])
def test_fails_open(env, stdin):
    r = env.run("agent_model_nudge.py", stdin)
    assert r.returncode == 0 and r.stdout == ""


def test_fails_open_when_state_dir_is_unwritable(env):
    os.makedirs(os.path.join(env.vars["XDG_STATE_HOME"]), exist_ok=True)
    # a file where the state directory should be: makedirs fails, the hook stays silent
    with open(os.path.join(env.vars["XDG_STATE_HOME"], "roommates"), "w") as fh:
        fh.write("x")
    r = env.run("agent_model_nudge.py", call())
    assert r.returncode == 0 and r.stdout == ""


def test_kill_switch(env):
    assert env.run("agent_model_nudge.py", call(), ROOMMATES_DISABLE="agent-model-nudge").stdout == ""
    env.write_config("[hooks]\nagent-model-nudge = false\n")
    assert env.run("agent_model_nudge.py", call()).stdout == ""
