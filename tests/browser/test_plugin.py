"""The SessionEnd hook, doctor, the CDP helper's own error handling, and the plugin's static files."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conftest import PLUGIN, free_port  # noqa: E402

HOOK = os.path.join(PLUGIN, "hooks", "session_end.py")


def read(*parts: str) -> str:
    with open(os.path.join(PLUGIN, *parts), encoding="utf-8") as fh:
        return fh.read()


NODE = shutil.which("node")


def load_hook():
    import importlib.util

    spec = importlib.util.spec_from_file_location("session_end", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- SessionEnd hook ---------------------------------------------------------------------------


def test_hook_decides_only_for_a_session_with_a_lease(env):
    hook = load_hook()
    assert hook.decide({}, {}) is None
    assert hook.decide({"session_id": 42}, {}) is None
    assert hook.decide({"session_id": "abcdef12-3456-7890"}, {}) is None  # no lease yet
    env.run("browser-lock", "lock")
    cmd = hook.decide({"session_id": "abcdef12-3456-7890"}, {})
    assert cmd[1:] == [os.path.join(PLUGIN, "hooks", "..", "bin", "browser-lock"), "stop", "--session", "abcdef12-3456-7890"]


def wait_for(fn, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def test_hook_stops_the_lease_in_the_background(env):
    env.update_chrome(pages=env.cdp_state()["pages"] + [{"target": "O1", "window": 50, "url": "x", "title": "other"}])
    env.run("browser-lock", "lock")
    r = env.run(HOOK, input=json.dumps({"hook_event_name": "SessionEnd", "session_id": "abcdef12-3456-7890", "reason": "exit"}))
    assert r.returncode == 0 and r.stdout == ""
    assert wait_for(lambda: env.lease() is None)
    assert wait_for(lambda: env.calls("close-window") == [["close-window", "--window", "101"]])


@pytest.mark.parametrize("how", ["env", "config"])
def test_hook_kill_switch(env, how):
    env.run("browser-lock", "lock")
    extra = {"ROOMMATES_DISABLE": "browser-session-end"} if how == "env" else {}
    if how == "config":
        env.config({"cdp_host": "127.0.0.1", "cdp_port": env.cdp_ports[0]}, extra="[hooks]\nbrowser-session-end = false\n")
    r = env.run(HOOK, input=json.dumps({"session_id": "abcdef12-3456-7890"}), env=extra)
    assert r.returncode == 0 and r.stdout == ""
    time.sleep(0.5)
    assert env.lease() is not None


@pytest.mark.parametrize("stdin", ["", "not json", "[1, 2]", '{"session_id": "../../etc"}'])
def test_hook_fails_open_on_garbage(env, stdin):
    r = env.run(HOOK, input=stdin)
    assert r.returncode == 0 and r.stdout == ""


def test_hook_fails_open_on_a_broken_config(env):
    (env.tmp / "config" / "roommates" / "config.toml").write_text("[browser\n")
    r = env.run(HOOK, input=json.dumps({"session_id": "abcdef12-3456-7890"}))
    assert r.returncode == 0 and r.stdout == ""


# --- doctor ------------------------------------------------------------------------------------


def run_doctor(env, plugin=PLUGIN):
    return env.run(os.path.join(plugin, "doctor.py"))


def test_doctor_warns_without_a_display(env):
    r = env.run(os.path.join(PLUGIN, "doctor.py"), env={"DISPLAY": "", "WAYLAND_DISPLAY": ""})
    assert "warn display: no display: use browser-up --headless" in r.stdout
    assert "display:" not in run_doctor(env).stdout  # DISPLAY is set in the test env


@pytest.mark.skipif(not NODE, reason="needs node on PATH")
def test_doctor_lines_and_exit_code(env):
    env.config({"cdp_host": "127.0.0.1", "cdp_port": free_port(), "mcp_port": free_port(), "node": NODE})
    r = run_doctor(env)
    lines = r.stdout.strip().splitlines()
    assert all(re.match(r"^(ok|warn|fail) [a-z-]+: .+", x) for x in lines), lines
    names = [x.split()[1].rstrip(":") for x in lines]
    for check in ("python", "config", "node", "files", "chrome", "cdp", "playwright-mcp", "mcp-server", "mcp-port"):
        assert check in names
    assert "cdp: nothing answers" in r.stdout and "warn mcp-port" in r.stdout
    assert r.returncode == (1 if "fail " in r.stdout else 0)


def test_doctor_chrome_not_running_is_ok_when_chrome_is_installed(env):
    # Between uses nothing answers on the CDP port; that is normal while there is a Chrome to start.
    env.config({"cdp_host": "127.0.0.1", "cdp_port": free_port(), "chrome": "/opt/fake/chrome"})
    assert "ok cdp: nothing answers on http://127.0.0.1:" in run_doctor(env).stdout


def test_doctor_chrome_not_running_warns_without_a_chrome(env):
    env.config({"cdp_host": "127.0.0.1", "cdp_port": free_port()})
    r = env.run(os.path.join(PLUGIN, "doctor.py"), env={"PATH": os.path.dirname(sys.executable)})
    if "ok chrome:" in r.stdout:
        pytest.skip("a Chrome sits next to this Python")
    assert "warn cdp: nothing answers" in r.stdout


def test_doctor_fails_on_bad_config_and_missing_files(env, tmp_path):
    env.config({"mcp_port": 70000, "cdp_port": free_port()})
    r = run_doctor(env)
    assert r.returncode == 1 and "fail config: [browser] mcp_port must be a TCP port" in r.stdout
    copy = tmp_path / "plugin"
    shutil.copytree(PLUGIN, copy)
    os.unlink(copy / "browser" / "overlay.js")
    env.config({"cdp_port": free_port(), "mcp_port": free_port(), "surprise": 1})
    r = run_doctor(env, str(copy))
    assert r.returncode == 1 and "fail files: missing browser/overlay.js" in r.stdout


def test_doctor_warns_on_unknown_keys(env):
    env.config({"cdp_port": free_port(), "mcp_port": free_port(), "colour": "orange"})
    assert "warn config: [browser] unknown keys: colour" in run_doctor(env).stdout


# --- cdp.mjs on its own ------------------------------------------------------------------------


@pytest.mark.skipif(not NODE, reason="needs node on PATH")
def test_cdp_helper_exit_codes():
    cdp = os.path.join(PLUGIN, "browser", "cdp.mjs")
    r = subprocess.run([NODE, cdp], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and "usage" in r.stdout
    port = free_port()  # nothing listens there
    r = subprocess.run([NODE, cdp, "--cdp", f"http://127.0.0.1:{port}", "version"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 3 and "isn't answering" in r.stderr


# --- static files ------------------------------------------------------------------------------


def test_plugin_files_are_valid():
    mcp = json.loads(read(".mcp.json"))
    assert mcp["mcpServers"]["browser"] == {
        "type": "http",
        "url": "http://localhost:${ROOMMATES_BROWSER_MCP_PORT:-18510}/mcp",
        "timeout": 120000,
    }
    hooks = json.loads(read("hooks", "hooks.json"))
    cmd = hooks["hooks"]["SessionEnd"][0]["hooks"][0]["command"]
    assert cmd.endswith("|| true") and "session_end.py" in cmd
    svc = json.loads(read("services", "browser-mcp.json"))
    assert svc["name"] == "roommates-browser-mcp" and svc["kind"] == "daemon"
    assert os.access(os.path.join(PLUGIN, "bin", svc["command"][0]), os.X_OK)
    for cli in ("browser-up", "browser-mcp", "browser-lock"):
        path = os.path.join(PLUGIN, "bin", cli)
        assert os.access(path, os.X_OK) and read("bin", cli).splitlines()[0] == "#!/usr/bin/env python3"


def test_skill_frontmatter():
    text = read("skills", "browser", "SKILL.md")
    m = re.match(r"^---\nname: (.+)\ndescription: (.+)\n---\n", text)
    assert m and m.group(1) == "browser"
    assert len(m.group(2)) < 450


def test_config_example_parses_and_matches_the_defaults():
    import browserlib as bl
    import roommates_common as rc

    text = read("config.example.toml")
    uncommented = re.sub(r"^# ([a-z_-]+ = .*?)(\s+#.*)?$", r"\1", text, flags=re.M)
    cfg = rc.parse_toml(uncommented)
    assert bl.settings(cfg) == bl.DEFAULTS
    assert set(cfg["browser"]) == set(bl.DEFAULTS)
