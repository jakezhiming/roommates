"""browser-up: finding Chrome, the start command per platform, starting, waiting and status.

Chrome is played by fake_chrome.py (it answers /json/version), on a free port in temp dirs."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conftest import HERE, load_cli  # noqa: E402

FAKE = os.path.join(HERE, "fake_chrome.py")


@pytest.fixture
def fake_chrome(env, tmp_path):
    """A `chrome` executable that runs fake_chrome.py; yields its argv log; kills what it started."""
    exe = tmp_path / "chrome"
    exe.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "chrome-argv.jsonl"
    env.vars["FAKE_CHROME_LOG"] = str(log)
    os.environ["FAKE_CHROME_LOG"] = str(log)
    env.config({"cdp_host": "127.0.0.1", "cdp_port": env.cdp_ports[0], "chrome": str(exe)})
    yield log
    if log.exists():
        for line in log.read_text().splitlines():
            try:
                os.kill(json.loads(line)["pid"], signal.SIGTERM)
            except (ProcessLookupError, ValueError, KeyError):
                pass


def started(log) -> list:
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def test_help(env):
    r = env.run("browser-up", "--help")
    assert r.returncode == 0 and "Exit codes" in r.stdout and "WSL2" in r.stdout


def test_status_when_down(env):
    r = env.run("browser-up", "status")
    assert r.returncode == 1 and r.stdout.startswith("down:")


def test_start_waits_for_cdp_then_is_a_no_op(env, fake_chrome):
    r = env.run("browser-up", "--wait", "10")
    assert r.returncode == 0, r.stderr
    assert "up: started FakeChrome/1.0 on http://127.0.0.1:" in r.stdout
    argv = started(fake_chrome)[0]["argv"]
    assert f"--remote-debugging-port={env.cdp_ports[0]}" in argv
    profile = os.path.join(env.vars["XDG_DATA_HOME"], "roommates", "chrome-profile")
    assert f"--user-data-dir={profile}" in argv and os.path.isdir(profile)
    for flag in (
        "--disable-features=CalculateNativeWinOcclusion",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
        "--no-first-run",
    ):
        assert flag in argv
    assert "--headless=new" not in argv
    r = env.run("browser-up")
    assert r.returncode == 0 and "already answers" in r.stdout and "warning" not in r.stderr
    assert len(started(fake_chrome)) == 1
    r = env.run("browser-up", "status")
    assert r.returncode == 0 and "up: FakeChrome/1.0" in r.stdout and "flags: ok" in r.stdout


def test_headless_and_extra_args(env, fake_chrome):
    env.config(
        {
            "cdp_host": "127.0.0.1",
            "cdp_port": env.cdp_ports[0],
            "chrome": json.loads(json.dumps(str(fake_chrome.parent / "chrome"))),
            "chrome_args": ["--window-size=900,700"],
        }
    )
    assert env.run("browser-up", "--headless", "--wait", "10").returncode == 0
    argv = started(fake_chrome)[0]["argv"]
    assert "--headless=new" in argv and argv[-1] == "--window-size=900,700"


def test_warns_about_a_chrome_without_the_flags(env, fake_chrome):
    port = env.cdp_ports[0]
    p = subprocess.Popen([sys.executable, FAKE, f"--remote-debugging-port={port}"])
    try:
        for _ in range(100):
            if env.run("browser-up", "status").returncode == 0:
                break
            time.sleep(0.05)
        r = env.run("browser-up")
        assert r.returncode == 0 and "already answers" in r.stdout
        assert "warning: this Chrome was started without --disable-features=CalculateNativeWinOcclusion" in r.stderr
        assert "flags: missing" in env.run("browser-up", "status").stdout
    finally:
        p.terminate()
        p.wait()


def test_print_and_dry_run_start_nothing(env, fake_chrome):
    r = env.run("browser-up", "--print")
    assert r.returncode == 0 and r.stdout.startswith(str(fake_chrome.parent / "chrome") + " --remote-debugging-port=")
    r = env.run("browser-up", "--dry-run")
    assert r.returncode == 0 and r.stdout.startswith("would run: ")
    assert started(fake_chrome) == []


def test_chrome_that_exits_or_never_answers(env, fake_chrome):
    r = env.run("browser-up", "--wait", "5", env={"FAKE_CHROME_MODE": "exit3"})
    assert r.returncode == 1 and "exited with code 3" in r.stderr and "fake chrome: simulated crash" in r.stderr
    r = env.run("browser-up", "--wait", "1", env={"FAKE_CHROME_MODE": "silent"})
    assert r.returncode == 1 and "didn't answer" in r.stderr and "chrome.log" in r.stderr


def test_no_display_says_headless_and_starts_nothing(env, fake_chrome):
    no_display = {"DISPLAY": "", "WAYLAND_DISPLAY": ""}
    r = env.run("browser-up", "--wait", "1", env=no_display)
    assert r.returncode == 1 and "no display" in r.stderr and "browser-up --headless" in r.stderr
    assert started(fake_chrome) == []
    r = env.run("browser-up", "--dry-run", env=no_display)
    assert r.returncode == 0 and "warning: no display" in r.stderr
    assert env.run("browser-up", "--headless", "--wait", "10", env=no_display).returncode == 0
    assert "--headless=new" in started(fake_chrome)[0]["argv"]


def test_no_display_check_is_linux_only(up, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    s = settings()
    for plat, ok in (("macos", True), ("wsl", True), ("linux", False)):
        assert (up.display_problem(s, plat, headless=False) is None) == ok, plat
    assert up.display_problem(settings(chrome_args=["--headless=new"]), "linux", headless=False) is None
    assert up.display_problem(settings(wsl_use_linux_chrome=True), "wsl", headless=False) is not None


def test_sandbox_failure_points_at_no_sandbox(env, fake_chrome):
    r = env.run("browser-up", "--wait", "5", env={"FAKE_CHROME_MODE": "sandbox"})
    assert r.returncode == 1 and "No usable sandbox" in r.stderr
    assert 'chrome_args = ["--no-sandbox"]' in r.stderr


def test_snap_chromium_is_skipped(env, tmp_path, monkeypatch, up):
    bindir = tmp_path / "snapbin"
    bindir.mkdir()
    shim = bindir / "chromium-browser"
    shim.write_text('#! /bin/sh\nexec /snap/bin/chromium "$@"\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    assert up.is_snap(str(shim)) and up.find_chrome(settings(), "linux") is None
    assert "only a snap Chromium found" in up.not_found_message()
    real = bindir / "chromium"
    real.write_bytes(b"\x7fELF fake binary")
    real.chmod(0o755)
    assert up.find_chrome(settings(), "linux") == str(real)
    r = env.run("browser-up", "--wait", "1", env={"PATH": str(bindir)})
    assert "snap Chromium" not in r.stderr


def test_no_chrome_found(env, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    r = env.run("browser-up", "--wait", "1", env={"PATH": str(empty)})
    assert r.returncode == 1 and "no Chrome or Chromium found" in r.stderr


# --- the command per platform (imported, no processes) ----------------------------------------


@pytest.fixture
def up(env):
    return load_cli("browser-up")


def settings(**over):
    import browserlib as bl

    s = dict(bl.DEFAULTS)
    s.update(over)
    return s


def ps_payloads(script: str) -> list:
    """The base64 strings the start script decodes, decoded."""
    import base64
    import re

    return [base64.b64decode(b).decode("utf-8") for b in re.findall(r"FromBase64String\('([A-Za-z0-9+/=]*)'\)", script)]


def test_wsl_starts_windows_chrome_through_powershell(up):
    s = settings(chrome=r"C:\Chrome\chrome.exe")
    argv = up.start_command(s, "wsl", up.find_chrome(s, "wsl"), headless=False)
    assert argv[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    script = argv[4]
    assert script.startswith("Start-Process -FilePath (")
    exe, line = ps_payloads(script)
    assert exe == r"C:\Chrome\chrome.exe"
    assert '"--user-data-dir=%LOCALAPPDATA%\\roommates\\chrome-profile"' in line
    assert '"--remote-debugging-port=9222"' in line and "CalculateNativeWinOcclusion" in line


def test_wsl_config_values_reach_powershell_as_data(up):
    """Config values never become PowerShell code: curly and straight quotes, $(...), backticks
    and spaces end up base64-encoded, and the Windows command line quotes each argument."""
    hostile = "C:\\Jane \u201cDoe\u201d\\$(Remove-Item x)`n'\u2019\"\\"
    s = settings(chrome=hostile + "chrome.exe", profile_dir=hostile, chrome_args=["--lang=$env:LANG x"])
    script = up.start_command(s, "wsl", up.find_chrome(s, "wsl"), headless=False)[4]
    for piece in ("Remove-Item", "\u201c", "\u2019", "Jane", "`n", "LANG"):
        assert piece not in script
    exe, line = ps_payloads(script)
    assert exe == hostile + "chrome.exe"
    assert up.win_quote("--user-data-dir=" + hostile) in line and '"--lang=%LANG% x"' in line


def test_win_quote_follows_the_msvc_rules(up):
    assert up.win_quote("plain") == '"plain"'
    assert up.win_quote("a b") == '"a b"'
    assert up.win_quote('say "hi"') == '"say \\"hi\\""'
    assert up.win_quote("C:\\dir\\") == '"C:\\dir\\\\"'
    assert up.win_quote('x\\"y') == '"x\\\\\\"y"'


def test_wsl_can_use_linux_chrome(up, tmp_path):
    s = settings(chrome=str(tmp_path / "chromium"), wsl_use_linux_chrome=True)
    argv = up.start_command(s, "wsl", up.find_chrome(s, "wsl"), headless=False)
    assert argv[0] == str(tmp_path / "chromium") and "--remote-debugging-port=9222" in argv


def test_macos_looks_in_applications(up, tmp_path, monkeypatch):
    app = tmp_path / "Google Chrome"
    app.write_text("")
    monkeypatch.setattr(up, "MAC_PATHS", [str(tmp_path / "missing"), str(app)])
    assert up.find_chrome(settings(), "macos") == str(app)


def test_win_to_wsl(up):
    assert up.win_to_wsl(r"C:\Program Files\x.exe") == "/mnt/c/Program Files/x.exe"


def test_missing_flags(up):
    full = (
        "chrome --disable-features=Foo,CalculateNativeWinOcclusion --disable-backgrounding-occluded-windows "
        "--disable-renderer-backgrounding --disable-background-timer-throttling"
    )
    assert up.missing_flags(full) == []
    assert up.missing_flags("chrome --remote-debugging-port=9222") == [
        "--disable-features=CalculateNativeWinOcclusion",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
    ]


def test_wsl_without_powershell_fails_with_a_hint(env, tmp_path):
    """Under WSL without Windows interop (or in a container on a WSL2 kernel) there is no
    powershell.exe: say what to set instead of crashing."""
    env.config({"chrome": r"C:\Chrome\chrome.exe", "cdp_port": 1})
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    r = env.run("browser-up", env={"ROOMMATES_PLATFORM": "wsl", "PATH": str(empty)})
    assert r.returncode == 1 and "Traceback" not in r.stderr
    assert "powershell.exe: not found" in r.stderr and "wsl_use_linux_chrome = true" in r.stderr
