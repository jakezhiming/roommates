"""The CLI's help and version, the core plugin's doctor.py, and its plugin files."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pytest
import roommates_common as rc

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates")


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["doctor"],
        ["config"],
        ["config", "init"],
        ["config", "validate"],
        ["link"],
        ["services"],
        ["services", "install"],
        ["services", "uninstall"],
        ["services", "status"],
    ],
)
def test_help(env, args):
    r = env.run(*args, "--help")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("usage: roommates")
    if len(args) <= 1:
        assert "Exit codes:" in r.stdout and "  roommates " in r.stdout


def test_version_and_usage_errors(env, cli):
    with open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")) as fh:
        version = json.load(fh)["version"]
    assert cli("version")[:2] == (0, f"roommates {version}\n")
    code, out, _ = cli()
    assert code == 2 and "usage: roommates" in out
    assert cli("frobnicate")[0] == 2
    assert cli("config")[0] == 0  # prints the config help
    code, _, err = cli("doctor", "--from-checkout", "--plugin-dir", "/nonexistent-dir")
    assert code == 1 and "no roommates plugin there" in err


def test_services_without_action_prints_help(env, cli):
    code, out, _ = cli("services")
    assert code == 0 and "usage: roommates services" in out


def doctor(env, **extra):
    return subprocess.run(
        [sys.executable, os.path.join(PLUGIN, "doctor.py")], capture_output=True, text=True, env=env.subprocess_env(**extra), timeout=30
    )


def test_plugin_doctor(env):
    r = doctor(env)
    assert r.returncode == 0, r.stdout
    lines = {ln.split(":", 1)[0]: ln for ln in r.stdout.splitlines()}
    assert "ok python" in lines and "ok python3" in lines
    assert lines["ok config"].endswith("(missing: all defaults; roommates config init writes it)")
    assert lines["warn bin_dir"].startswith("warn bin_dir: ~/.local/bin is not on PATH")
    r = doctor(env, PATH=f"{env.bin_dir}:/usr/bin:/bin")
    assert "ok bin_dir: ~/.local/bin is on PATH" in r.stdout


def test_plugin_doctor_bad_config(env):
    env.write_config("[general\n")
    r = doctor(env)
    assert r.returncode == 1 and "fail config:" in r.stdout
    env.write_config("[general]\nbin_dir = false\n")
    r = doctor(env)
    assert r.returncode == 1 and "fail bin_dir: [general] bin_dir must be a path" in r.stdout


def test_config_example_is_valid():
    with open(os.path.join(PLUGIN, "config.example.toml")) as fh:
        cfg = rc._MiniToml(fh.read()).parse()
    assert cfg == {"general": {"notify": "auto", "bin_dir": "~/.local/bin"}}


def test_skill_frontmatter():
    with open(os.path.join(PLUGIN, "skills", "setup", "SKILL.md")) as fh:
        text = fh.read()
    m = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", text)
    assert m and m.group(1) == "setup"
    assert len(m.group(2)) < 450


def test_cli_is_executable():
    assert os.access(os.path.join(PLUGIN, "bin", "roommates"), os.X_OK)
