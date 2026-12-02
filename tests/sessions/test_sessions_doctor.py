"""doctor.py for roommates-sessions: output format, config validation, exit codes."""

import importlib.util
import os
import re
import subprocess
import sys

import pytest

_spec = importlib.util.spec_from_file_location("sessions_helpers_doctor", os.path.join(os.path.dirname(__file__), "conftest.py"))
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)

DOCTOR = os.path.join(h.PLUGIN, "doctor.py")


def doctor():
    return subprocess.run([sys.executable, DOCTOR], capture_output=True, text=True)


def lines(out):
    return {m.group(2): (m.group(1), m.group(3)) for m in re.finditer(r"^(ok|warn|fail) ([\w-]+): (.*)$", out, re.M)}


def test_defaults_warn_but_pass():
    r = doctor()
    assert r.returncode == 0, r.stdout
    got = lines(r.stdout)
    assert len(got) == len(r.stdout.strip().splitlines()), "every line is `level check: detail`"
    assert got["python"][0] == "ok" and got["git"][0] == "ok"
    assert got["worktree-roots"][0] == "warn"
    assert got["transcripts"][0] == "warn"


def test_configured_roots_and_transcripts(tmp_path):
    (tmp_path / "code").mkdir()
    h.write_config(f'[sessions]\nworktree_roots = ["{tmp_path / "code"}"]\ndigest_max_chars = 30000\n')
    h.write_transcript("aaaa1111-0000-4000-8000-000000000001", [])
    got = lines(doctor().stdout)
    assert got["worktree-roots"][0] == "ok" and got["transcripts"] == ("ok", f"1 under {os.environ['CLAUDE_CONFIG_DIR']}/projects")
    assert got["config"][0] == "ok"


@pytest.mark.parametrize(
    "cfg,needle",
    [
        ("[sessions]\ndigest_max_chars = 5\n", "digest_max_chars"),
        ('[sessions]\nworktree_dir = "/abs"\n', "worktree_dir"),
        ("[sessions]\nsweep_min_age_minutes = -1\n", "sweep_min_age_minutes"),
        ('[sessions]\nmove_skip_ignored = ["a/b"]\n', "move_skip_ignored"),
        ("[sessions\n", "config.toml"),
    ],
)
def test_bad_config_fails(cfg, needle):
    h.write_config(cfg)
    r = doctor()
    assert r.returncode == 1
    level, detail = lines(r.stdout)["config"]
    assert level == "fail" and needle in detail


def test_unknown_key_warns():
    h.write_config("[sessions]\nworktree_root = []\n")
    r = doctor()
    assert r.returncode == 0 and lines(r.stdout)["config"][0] == "warn"


def test_missing_root_warns(tmp_path):
    h.write_config(f'[sessions]\nworktree_roots = ["{tmp_path / "nope"}"]\n')
    assert lines(doctor().stdout)["worktree-roots"][0] == "warn"


def _doctor_module():
    spec = importlib.util.spec_from_file_location("sessions_doctor_under_test", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    "listing,loaded",
    [
        ("PID\tStatus\tLabel\n-\t0\tdev.roommates.worktree-sweep", True),
        ("PID\tStatus\tLabel\n-\t0\tdev.roommates.worktree-sweep.old", False),
        ("PID\tStatus\tLabel\n-\t0\tdev.roommates.mem-watch", False),
    ],
)
def test_sweep_timer_on_macos_uses_the_core_launchd_label(monkeypatch, listing, loaded):
    d = _doctor_module()
    monkeypatch.setattr(d.rc, "platform_name", lambda: "macos")
    monkeypatch.setattr(d.rc, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(d, "_run", lambda cmd, timeout=2: (0, listing))
    level, _, detail = d.check_timer()
    assert level == "ok" and ("is loaded" in detail) == loaded
