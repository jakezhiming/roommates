"""The services the real plugins ship, loaded and rendered by the core, with no service manager.

A services/*.json the core rejects is skipped at install time with only a warning, so a broken
spec would go unnoticed until someone tried to install it. These tests load every plugin's real
files through the same loader `roommates services` uses.
"""

from __future__ import annotations

import glob
import importlib.util
import os

import core_plugins as cp
import core_services as cs
import pytest
import roommates_common as rc

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGINS_DIR = os.path.join(ROOT, "plugins")
SPECS = sorted(glob.glob(os.path.join(PLUGINS_DIR, "*", "services", "*.json")))
TWO_DBS = {"dev": {"databases": [{"name": "app-dev", "port": 18520}, {"name": "app-test", "port": 18521}]}}


@pytest.fixture
def real():
    return cp.from_dir(PLUGINS_DIR, "checkout")


def test_there_are_specs_to_check():
    assert len(SPECS) >= 5


@pytest.mark.parametrize("spec", SPECS, ids=lambda p: os.path.relpath(p, PLUGINS_DIR))
def test_every_real_spec_loads(env, real, spec):
    owner = next(p for p in real if spec.startswith(p.path + os.sep))
    services, problems = cs.load([owner])
    assert problems == []
    assert os.path.basename(spec) in {os.path.basename(s.source) for s in services}


def test_all_real_specs_load_together(env, real):
    services, problems = cs.load(real)
    assert problems == []
    assert len(services) == len(SPECS)  # no name clashes between plugins


def test_pg_mcp_renders_one_instance_per_database(env, real, monkeypatch):
    monkeypatch.setattr(rc, "platform_name", lambda: "linux")
    services, _ = cs.load(real)
    pg = cs.select(services, ["pg-mcp"])[0]
    assert pg.name == "roommates-pg-mcp" and pg.plugin.name == "roommates-dev"
    assert pg.instances(TWO_DBS) == ["app-dev", "app-test"]

    units = cs.systemd_units(pg, "/sh/bin", "/usr/bin")
    assert list(units) == ["roommates-pg-mcp@.service"]
    text = units["roommates-pg-mcp@.service"]
    assert "ExecStart=/sh/bin/pg-mcp serve %i\n" in text
    assert "(%i)" in text and "{name}" not in text

    plan = cs.plan_install([pg], TWO_DBS, "/sh/bin", "/usr/bin", "systemd")
    assert [os.path.basename(p) for p, _, _ in plan.writes] == ["roommates-pg-mcp@.service"]
    enable = next(c for c, _ in plan.cmds if c[:3] == ["systemctl", "--user", "enable"])
    assert enable[-2:] == ["roommates-pg-mcp@app-dev.service", "roommates-pg-mcp@app-test.service"]


def test_pg_mcp_launchd_labels(env, real, monkeypatch):
    monkeypatch.setattr(rc, "platform_name", lambda: "macos")
    services, _ = cs.load(real)
    pg = cs.select(services, ["pg-mcp"])[0]
    plan = cs.plan_install([pg], TWO_DBS, "/sh/bin", "/usr/bin", "launchd")
    assert [os.path.basename(p) for p, _, _ in plan.writes] == [
        "dev.roommates.pg-mcp.app-dev.plist",
        "dev.roommates.pg-mcp.app-test.plist",
    ]


def test_sessions_doctor_looks_for_the_names_the_core_gives(env, real):
    """roommates-sessions' doctor checks the sweep timer by unit name and launchd label."""
    path = os.path.join(PLUGINS_DIR, "roommates-sessions", "doctor.py")
    spec = importlib.util.spec_from_file_location("sessions_doctor_for_core", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    services, _ = cs.load(real)
    sweep = cs.select(services, ["worktree-sweep"])[0]
    assert cs.systemd_targets(sweep, []) == [mod.TIMER + ".timer"]
    assert cs.launchd_label(sweep.name) == mod.LAUNCHD_LABEL


def test_every_real_service_renders(env, real):
    services, _ = cs.load(real)
    for svc in services:
        files = cs.systemd_units(svc, "/sh/bin", "/usr/bin")
        assert all(f.startswith(svc.name) for f in files)
        assert cs.launchd_plist(svc, "/sh/bin", "/usr/bin", "x" if svc.instances_from else "")
