"""doctor.py for roommates-guards."""

from __future__ import annotations

import os
import subprocess
import sys

from guards_helpers import PLUGIN


def doctor(env, *args, **extra):
    return subprocess.run(
        [sys.executable, os.path.join(PLUGIN, "doctor.py"), *args],
        capture_output=True,
        text=True,
        env=env.subprocess_env(**extra),
        timeout=30,
    )


def lines(r):
    return {line.split(":", 1)[0]: line for line in r.stdout.splitlines()}


def test_defaults(env):
    r = doctor(env)
    assert r.returncode == 0, r.stdout
    got = lines(r)
    assert got["ok python"].startswith("ok python")
    assert "missing: all defaults" in got["ok config"]
    assert got["ok hook self-match-guard"].endswith("on (default)")
    assert got["ok hook write-guard"].endswith("off (default)")
    assert got["ok write rules"].endswith("0 rule(s) compile")
    assert all(line.split()[0] in ("ok", "warn", "fail") for line in r.stdout.splitlines())


def test_switches_and_rules(env):
    env.write_config("[hooks]\nwrite-guard = true\ncontext-nudge = false\n[[guards.write.rules]]\nmatch = 'x'\n")
    got = lines(doctor(env, ROOMMATES_DISABLE="agent-model-nudge"))
    assert got["ok hook write-guard"].endswith("on (config)")
    assert got["ok hook context-nudge"].endswith("off (config)")
    assert got["ok hook agent-model-nudge"].endswith("off (ROOMMATES_DISABLE)")
    assert got["ok write rules"].endswith("1 rule(s) compile")


def test_on_without_rules_warns(env):
    env.write_config("[hooks]\nwrite-guard = true\n")
    r = doctor(env)
    assert r.returncode == 0 and "warn write rules" in r.stdout


def test_bad_rule_fails(env):
    env.write_config("[[guards.write.rules]]\nmatch = '(x'\n")
    r = doctor(env)
    assert r.returncode == 1 and "fail write rules: rule 1: bad `match` regex" in r.stdout


def test_bad_config_fails(env):
    env.write_config("x = = 1\n")
    r = doctor(env)
    assert r.returncode == 1 and "fail config" in r.stdout


def test_bad_settings_warn(env):
    env.write_config('[guards.agent_model]\nwindow_minutes = -1\nread_words = "check"\n[guards.context]\nfirst_tokens = "big"\n')
    r = doctor(env)
    assert r.returncode == 0
    assert "warn guards.agent_model: read_words must be a list of strings; window_minutes must be a positive number" in r.stdout
    assert "warn guards.context: first_tokens must be a positive number" in r.stdout


def test_help(env):
    r = doctor(env, "--help")
    assert r.returncode == 0 and "Exit codes" in r.stdout


def test_missing_python3_only_fails_when_the_write_guard_is_on(env, tmp_path):
    empty = tmp_path / "emptybin"
    empty.mkdir()
    r = doctor(env, PATH=str(empty))
    assert r.returncode == 0 and "warn python3: not on PATH" in r.stdout
    env.write_config("[hooks]\nwrite-guard = true\n[[guards.write.rules]]\nmatch = 'x'\n")
    r = doctor(env, PATH=str(empty))
    assert r.returncode == 1 and "fail python3: not on PATH, and the write guard is on" in r.stdout
