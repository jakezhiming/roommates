"""handoff-save: file written, clipboard tool chosen per platform, --no-clipboard, --dry-run."""

import datetime as dt
import importlib.util
import os
import stat
import sys

import pytest

_spec = importlib.util.spec_from_file_location("sessions_helpers_handoff", os.path.join(os.path.dirname(__file__), "conftest.py"))
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)

hs = h.load_cli("handoff-save")
PROMPT = "# Fix the checkout total\n\nThe cart total rounds twice. Done means the refund test passes.\n"
TOOLS = ["pbcopy", "clip.exe", "wl-copy", "xclip", "xsel"]


def handoffs_dir():
    return os.path.join(os.environ["XDG_STATE_HOME"], "roommates", "handoffs")


@pytest.fixture
def fake_tools(tmp_path):
    """Fake clipboard tools that write stdin to <tool>.out, alone on PATH."""
    d = tmp_path / "fakebin"
    d.mkdir()
    out = tmp_path / "clip"
    out.mkdir()
    for name in TOOLS:
        p = d / name
        p.write_text(f"#!{sys.executable}\nimport sys\nopen({str(out / (name + '.out'))!r}, 'wb').write(sys.stdin.buffer.read())\n")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return {"PATH": str(d), "DISPLAY": ":99", "WAYLAND_DISPLAY": "wayland-9"}, out


def test_saves_prints_and_copies(fake_tools):
    env, out = fake_tools
    r = h.run_cli("handoff-save", input=PROMPT, env=env)
    assert r.returncode == 0, r.stderr
    path = os.path.join(handoffs_dir(), f"{dt.date.today().isoformat()}-fix-the-checkout-total.md")
    with open(path, encoding="utf-8") as fh:
        assert fh.read() == PROMPT
    assert r.stdout.startswith(PROMPT) and f"saved: {path}" in r.stdout
    copied = list(out.iterdir())
    assert len(copied) == 1
    data = copied[0].read_bytes()
    text = data.decode("utf-16-le").lstrip("﻿") if copied[0].name == "clip.exe.out" else data.decode()
    assert text == PROMPT
    assert f"clipboard: copied with {copied[0].name[:-4]}" in r.stdout


def test_second_save_gets_a_new_name_and_title_option(tmp_path, fake_tools):
    env, _ = fake_tools
    src = tmp_path / "p.md"
    src.write_text(PROMPT)
    h.run_cli("handoff-save", "--title", "Cart: rounding!", str(src), env=env)
    r = h.run_cli("handoff-save", "--title", "Cart: rounding!", str(src), env=env)
    names = sorted(os.listdir(handoffs_dir()))
    day = dt.date.today().isoformat()
    assert names == [f"{day}-cart-rounding-2.md", f"{day}-cart-rounding.md"]
    assert r.returncode == 0


def test_no_clipboard(fake_tools):
    env, out = fake_tools
    r = h.run_cli("handoff-save", "--no-clipboard", input=PROMPT, env=env)
    assert r.returncode == 0 and "clipboard: skipped" in r.stdout
    assert list(out.iterdir()) == []


def test_no_tool_available_still_saves(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    r = h.run_cli("handoff-save", input=PROMPT, env={"PATH": str(empty), "DISPLAY": "", "WAYLAND_DISPLAY": ""})
    assert r.returncode == 0 and "no working clipboard tool" in r.stdout
    assert len(os.listdir(handoffs_dir())) == 1


def test_dry_run_writes_nothing(fake_tools):
    env, out = fake_tools
    r = h.run_cli("handoff-save", "--dry-run", input=PROMPT, env=env)
    assert r.returncode == 0 and "would save to" in r.stdout and "would copy with" in r.stdout
    assert not os.path.exists(handoffs_dir()) or os.listdir(handoffs_dir()) == []
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("args,stdin,msg", [([], "\n\n", "empty"), (["/nonexistent/prompt.md"], None, "can't read")])
def test_errors(args, stdin, msg):
    r = h.run_cli("handoff-save", *args, input=stdin)
    assert r.returncode == 1 and msg in r.stderr


@pytest.mark.parametrize(
    "platform,env,present,expect",
    [
        ("macos", {}, TOOLS, "pbcopy"),
        ("wsl", {"DISPLAY": ":0"}, TOOLS, "clip.exe"),
        ("wsl", {"WAYLAND_DISPLAY": "w"}, ["wl-copy"], "wl-copy"),
        ("linux", {"WAYLAND_DISPLAY": "w", "DISPLAY": ":0"}, TOOLS, "wl-copy"),
        ("linux", {"DISPLAY": ":0"}, TOOLS, "xclip"),
        ("linux", {"DISPLAY": ":0"}, ["xsel"], "xsel"),
        ("linux", {}, TOOLS, None),
        ("macos", {}, [], None),
    ],
)
def test_clipboard_choice(platform, env, present, expect):
    cmd = hs.clipboard_command(platform, env, which=lambda n: n in present)
    assert (cmd[0] if cmd else None) == expect


def test_slugify():
    assert hs.slugify("  Fix: the Cart total (v2)! ") == "fix-the-cart-total-v2"
    assert hs.slugify("???") == "handoff"
    assert len(hs.slugify("word " * 40)) <= 50


def test_help():
    r = h.run_cli("handoff-save", "--help")
    assert r.returncode == 0 and "Exit codes" in r.stdout
