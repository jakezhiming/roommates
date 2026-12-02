"""`roommates doctor`: aggregate each plugin's doctor.py, add the cross-plugin checks."""

from __future__ import annotations

import json
import os
import subprocess
import time

import core_doctor
import core_plugins as cp
import pytest

OK = """
print("ok thing: fine")
print("warn other thing: could be better")
"""
FAIL = """
import sys
print("ok python: 3.x")
print("fail docker: not running")
sys.exit(1)
"""


def plugin(env, name, doctor, **kw):
    path = env.make_plugin(name, "1.0.0", doctor=doctor, **kw)
    env.install(name, path)
    return path


def test_aggregates_and_exit_0(env):
    plugin(env, "roommates-alpha", OK)
    r = env.run("doctor")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    assert out.splitlines()[0].startswith("roommates 1.0.0 on ")
    assert "Claude Code: 9.9.9 (Claude Code)" in out
    assert "config: ~/.config/roommates/config.toml missing (all defaults; roommates config init)" in out
    block = out.split("\nroommates-alpha  1.0.0, installed: ~/.claude/plugins/cache/roommates/roommates-alpha/1.0.0\n", 1)[1]
    assert block.startswith("  ok thing: fine\n  warn other thing: could be better\n")
    assert "\nroommates  " in out and "  ok python: " in out  # the core plugin's own doctor.py
    assert out.rstrip().splitlines()[-1].endswith("0 fail")


def test_fail_line_exits_1(env):
    plugin(env, "roommates-alpha", FAIL)
    r = env.run("doctor")
    assert r.returncode == 1
    assert "  fail docker: not running" in r.stdout


def test_hanging_doctor_times_out(env, tmp_path):
    marker = tmp_path / "child.pid"
    plugin(
        env,
        "roommates-alpha",
        f"""
        import subprocess, sys, time
        print("ok started: yes", flush=True)
        child = subprocess.Popen(["sleep", "60"])
        open({str(marker)!r}, "w").write(str(child.pid))
        time.sleep(60)
        """,
    )
    start = time.monotonic()
    r = env.run("doctor", "--timeout", "1.5")
    assert time.monotonic() - start < 15
    assert r.returncode == 1
    assert "  ok started: yes" in r.stdout
    assert "  fail doctor: doctor.py didn't finish in 1.5 s (stopped)" in r.stdout
    pid = int(marker.read_text())
    for _ in range(50):  # the whole process group was stopped, the grandchild too
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout.strip()
        if not state or state.startswith("Z"):
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        pytest.fail("the doctor's child process survived the timeout")


def test_crash_without_fail_line_is_a_fail(env):
    plugin(env, "roommates-alpha", 'print("ok a: b")\nraise SystemExit("boom")\n')
    r = env.run("doctor", "--plugin", "alpha")
    assert r.returncode == 1
    assert "  fail doctor: doctor.py exited 1: boom" in r.stdout


def test_missing_doctor_and_odd_output(env):
    env.install("roommates-alpha", env.make_plugin("roommates-alpha", "1.0.0"))
    plugin(env, "roommates-beta", 'print("some free text")\n')
    plugin(env, "roommates-gamma", "pass\n")
    r = env.run("doctor")
    assert r.returncode == 0
    assert "  warn doctor: no doctor.py in this plugin" in r.stdout
    assert "\n  some free text\n" in r.stdout
    assert "  warn doctor: doctor.py printed no checks" in r.stdout


def test_doctors_run_in_the_callers_directory(env, tmp_path, monkeypatch):
    path = plugin(env, "roommates-alpha", 'import os\nprint("ok cwd: " + os.getcwd())\n')
    project = tmp_path / "my-project"
    project.mkdir()
    monkeypatch.chdir(project)
    r = core_doctor.run_doctor(cp.Plugin("roommates-alpha", path), timeout=10)
    assert r["checks"] == [{"level": "ok", "check": "cwd", "detail": str(project)}]


def test_json(env):
    plugin(env, "roommates-alpha", FAIL)
    r = env.run("doctor", "--json")
    assert r.returncode == 1
    report = json.loads(r.stdout)
    assert set(report) == {"roommates", "platform", "claude", "config", "plugins", "summary"}
    alpha = next(p for p in report["plugins"] if p["name"] == "roommates-alpha")
    assert alpha["exit"] == 1 and alpha["source"] == "installed"
    assert {"level": "fail", "check": "docker", "detail": "not running"} in alpha["checks"]
    assert report["summary"]["fail"] == 1
    assert report["config"] == {"path": "~/.config/roommates/config.toml", "exists": False, "error": None}


def test_plugin_filter(env):
    plugin(env, "roommates-alpha", FAIL)
    plugin(env, "roommates-beta", OK)
    r = env.run("doctor", "--plugin", "roommates-beta", "--json")
    assert r.returncode == 0
    assert [p["name"] for p in json.loads(r.stdout)["plugins"]] == ["roommates-beta"]
    r = env.run("doctor", "--plugin", "nope")
    assert r.returncode == 1 and "roommates-nope isn't installed" in r.stderr


def test_config_checks(env):
    plugin(env, "roommates-alpha", OK, example="[alpha]\n# port = 1\n")
    env.write_config("[alpha]\nport = 2\n[alpah]\nport = 3\n")
    r = env.run("doctor")
    assert "  warn config: alpah.port: no installed plugin reads it" in r.stdout
    env.write_config("[alpha\n")
    r = env.run("doctor")
    assert r.returncode == 1
    assert "config: ~/.config/roommates/config.toml doesn't parse:" in r.stdout
    assert "  fail config: ~/.config/roommates/config.toml doesn't parse" in r.stdout


def test_keys_of_plugins_not_installed_are_one_line(env):
    plugin(env, "roommates-alpha", OK, example="[alpha]\n# port = 1\n")
    env.write_config("[alpha]\nport = 2\n[browser]\ncdp_port = 1\nmcp_port = 2\n[dev]\nx = 1\n")
    r = env.run("doctor")
    assert "warn config" not in r.stdout
    assert "  ok config keys: not checked, [browser]: roommates-browser not installed; [dev]: roommates-dev not installed" in r.stdout


def test_cross_checks_in_process(env, monkeypatch):
    """Shims and services show up under the core plugin."""
    import roommates_common as rc

    monkeypatch.setattr(rc, "platform_name", lambda: "linux")
    monkeypatch.setattr(core_doctor.core_services, "systemd_booted", lambda: True)
    plugin(env, "roommates-alpha", OK, clis=("alpha-cli",))
    report = core_doctor.doctor(cp.discover(), timeout=10)
    core = next(p for p in report["plugins"] if p["name"] == "roommates")
    checks = {(c["level"], c["check"]) for c in core["checks"]}
    assert ("ok", "shims") in checks


def test_claude_version(env, monkeypatch, tmp_path):
    assert core_doctor.claude_version() == "9.9.9 (Claude Code)"
    env.write_exe(os.path.join(env.fakebin, "claude"), "#!/bin/sh\nsleep 30\n")
    start = time.monotonic()
    assert core_doctor.claude_version(timeout=0.5) == "no answer in 0.5 s"
    assert time.monotonic() - start < 10
    os.unlink(os.path.join(env.fakebin, "claude"))
    monkeypatch.setenv("PATH", env.fakebin)
    assert core_doctor.claude_version() == "not found on PATH"


def test_parse_lines():
    got = core_doctor.parse_lines("ok a: b\nwarn c d: e: f\nfail x:\n\njunk\n")
    assert got == [
        {"level": "ok", "check": "a", "detail": "b"},
        {"level": "warn", "check": "c d", "detail": "e: f"},
        {"level": "fail", "check": "x", "detail": ""},
        {"level": "info", "check": "", "detail": "junk"},
    ]
