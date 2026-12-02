"""doctor.py for roommates-dev."""

from __future__ import annotations

import os
import subprocess
import sys

DOCTOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "plugins", "roommates-dev", "doctor.py")


def doctor(denv, **env) -> subprocess.CompletedProcess:
    e = dict(denv)
    e.update(env)
    return subprocess.run([sys.executable, DOCTOR], env=e, capture_output=True, text=True, timeout=30)


def lines(r: subprocess.CompletedProcess) -> list:
    return r.stdout.strip().splitlines()


def test_no_config_passes(denv):
    r = doctor(denv)
    assert r.returncode == 0, r.stdout
    assert all(line.split(" ", 1)[0] in ("ok", "warn") for line in lines(r))
    assert any(line.startswith("ok python:") for line in lines(r))
    assert any(line.startswith("ok config: 0 database") for line in lines(r))


def test_missing_secret_fails_and_loose_mode_warns(denv, h, tmp_path):
    port = h.free_port()
    denv.config(f'[dev.pg_mcp]\npython = "{tmp_path / "nope"}"\n\n[[dev.databases]]\nname = "a"\nport = {port}\nurl_env = "A_URL"\n')
    denv.secrets("OTHER=1\n", mode=0o644)
    r = doctor(denv)
    assert r.returncode == 1
    out = r.stdout
    assert "fail secret A_URL: missing from" in out
    assert "warn secrets.env mode: 644" in out
    assert "warn postgres-mcp: not installed" in out
    assert f"warn pg-mcp a: nothing on 127.0.0.1:{port}" in out


def test_secret_present_is_ok(denv, h):
    denv.config(f'[[dev.databases]]\nname = "a"\nport = {h.free_port()}\nurl_env = "A_URL"\n')
    denv.secrets("A_URL=postgresql://x\n")
    r = doctor(denv)
    assert "ok secret A_URL: set" in r.stdout and "ok secrets.env mode: 600" in r.stdout
    assert "postgresql://x" not in r.stdout


def test_bad_config_fails(denv):
    denv.config('[[dev.databases]]\nname = "a"\nport = 1\nurl_env = "A"\n')
    r = doctor(denv)
    assert r.returncode == 1 and "fail config dev.databases: " in r.stdout
    denv.config("[dev\n")
    r = doctor(denv)
    assert r.returncode == 1 and "fail config:" in r.stdout


def test_no_engine_warns(denv, tmp_path):
    empty = tmp_path / "bin"
    empty.mkdir()
    r = doctor(denv, PATH=str(empty))
    assert r.returncode == 0
    assert "warn container engine: none of docker, podman found" in r.stdout
