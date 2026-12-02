"""roommates-memory's plugin files: doctor, config example, hooks.json, services, CLIs' --help."""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

import pytest
import roommates_common as rc
from memfakes import PLUGIN

sys.path.insert(0, PLUGIN)
import doctor  # noqa: E402


def test_config_example_parses_and_is_valid():
    with open(os.path.join(PLUGIN, "config.example.toml"), encoding="utf-8") as fh:
        text = fh.read()
    cfg = rc._MiniToml(text).parse()
    assert doctor.config_problems(cfg) == []
    assert cfg["memory"]["floor_gb"] == "auto" and cfg["memory"]["jest_max_workers"] == 4
    tomllib = pytest.importorskip("tomllib")
    assert cfg == tomllib.loads(text)


@pytest.mark.parametrize(
    "memory,needle",
    [
        ({"floor_gb": "lots"}, "memory.floor_gb must be"),
        ({"kill_gb": -1}, "memory.kill_gb must be"),
        ({"max_parallel": 0}, "memory.max_parallel must be a positive number"),
        ({"cap_workers": "yes"}, "memory.cap_workers must be true or false"),
        ({"wait_seconds": 118}, "must stay 5 s under the hook timeout"),
        ({"costs": {"build": "big"}}, "[memory.costs] values must be numbers"),
        ({"heavy": [{"cost_gb": 1}]}, "needs match"),
        ({"heavy": [{"match": "("}]}, "not a valid regex"),
    ],
)
def test_config_problems(memory, needle):
    assert any(needle in p for p in doctor.config_problems({"memory": memory}))


def run_doctor(tmp_path, config: str | None):
    if config is not None:
        (tmp_path / "config.toml").write_text(config)
    return subprocess.run([sys.executable, os.path.join(PLUGIN, "doctor.py")], capture_output=True, text=True, timeout=30)


def test_doctor_ok(tmp_path):
    r = run_doctor(tmp_path, None)
    assert r.returncode == 0, r.stdout
    lines = r.stdout.splitlines()
    assert all(ln.split(" ", 1)[0] in ("ok", "warn") for ln in lines)
    assert any(ln.startswith("ok thresholds:") for ln in lines)


def test_doctor_fails_on_bad_config(tmp_path):
    r = run_doctor(tmp_path, "[memory]\nfloor_gb = -2\n")
    assert r.returncode == 1 and "fail config: memory.floor_gb" in r.stdout
    r = run_doctor(tmp_path, "memory = = 1\n")
    assert r.returncode == 1 and "fail config:" in r.stdout


def test_doctor_reports_kill_switch(tmp_path):
    r = run_doctor(tmp_path, '[hooks]\nheavy-cmd-guard = false\n[general]\nnotify = "none"\n')
    assert "warn hook: heavy-cmd-guard off" in r.stdout and "warn notifications: turned off" in r.stdout


def test_hooks_json():
    with open(os.path.join(PLUGIN, "hooks", "hooks.json"), encoding="utf-8") as fh:
        hooks = json.load(fh)
    (entry,) = hooks["hooks"]["PreToolUse"]
    (h,) = entry["hooks"]
    assert entry["matcher"] == "Bash|Monitor" and h["command"].endswith("|| true")
    assert os.path.exists(os.path.join(PLUGIN, "hooks", "heavy_cmd_guard.py"))
    assert h["timeout"] == doctor.HOOK_TIMEOUT and h["timeout"] > 100 + 5  # longer than the default wait


def test_services():
    files = sorted(glob.glob(os.path.join(PLUGIN, "services", "*.json")))
    assert [os.path.basename(f) for f in files] == ["mem-watch.json", "stop-idle-sessions.json"]
    for f in files:
        with open(f, encoding="utf-8") as fh:
            s = json.load(fh)
        assert s["name"].startswith("roommates-") and s["kind"] == "timer" and s["interval_seconds"] > 0
        assert os.access(os.path.join(PLUGIN, "bin", s["command"][0]), os.X_OK)


@pytest.mark.parametrize("cli", ["mem-watch", "stop-idle-sessions"])
def test_cli_help(cli):
    r = subprocess.run([os.path.join(PLUGIN, "bin", cli), "--help"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "Exit codes" in r.stdout and "--dry-run" in r.stdout


@pytest.mark.parametrize("cli", ["mem-watch", "stop-idle-sessions"])
def test_cli_bad_config(tmp_path, cli):
    (tmp_path / "config.toml").write_text("x = = 1\n")
    r = subprocess.run([os.path.join(PLUGIN, "bin", cli), "--dry-run"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and r.stderr.startswith(f"{cli}: bad config")
