"""`roommates services`: systemd units and launchd agents from services/*.json.

The service manager is always the fake on PATH (see conftest); the platform is set per test.
"""

from __future__ import annotations

import os
import plistlib

import core_plugins as cp
import core_services as cs
import pytest
import roommates_common as rc

DAEMON = {
    "name": "roommates-alpha-server",
    "description": "Shared alpha server",
    "command": ["alpha-server", "--port", "0"],
    "kind": "daemon",
    "platforms": ["linux", "wsl", "macos"],
}
TIMER = {
    "name": "roommates-alpha-sweep",
    "description": "Sweep alpha things",
    "command": ["alpha-sweep", "--quiet"],
    "kind": "timer",
    "interval_seconds": 1800,
    "platforms": ["linux", "wsl", "macos"],
}
PER_DB = {
    "name": "roommates-alpha-db",
    "description": "One alpha server per database",
    "command": ["alpha-server", "--db", "{name}", "--label", "db {name} 100%"],
    "kind": "daemon",
    "instances_from": "dev.databases",
    "platforms": ["linux", "wsl", "macos"],
}


@pytest.fixture
def alpha(env):
    path = env.make_plugin(
        "roommates-alpha",
        "1.0.0",
        clis=("alpha-server", "alpha-sweep"),
        services={"server.json": DAEMON, "sweep.json": TIMER, "per-db.json": PER_DB},
    )
    env.install("roommates-alpha", path)
    return path


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(rc, "platform_name", lambda: "linux")
    monkeypatch.setattr(cs, "systemd_booted", lambda: True)


@pytest.fixture
def macos(monkeypatch):
    monkeypatch.setattr(rc, "platform_name", lambda: "macos")


def plugin(env, alpha):
    return next(p for p in cp.discover() if p.name == "roommates-alpha")


# ---------------------------------------------------------------------------------------------
# service files
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change,needle",
    [
        ({"name": "alpha"}, "name must look like roommates-<word>"),
        ({"command": []}, "command must be a non-empty list"),
        ({"command": ["no-such-cli"]}, "is not a CLI in roommates-alpha/bin/"),
        ({"kind": "cron"}, 'kind must be "daemon" or "timer"'),
        ({"kind": "timer"}, "a timer needs interval_seconds"),
        ({"kind": "timer", "interval_seconds": True}, "a timer needs interval_seconds"),
        ({"platforms": ["windows"]}, "platforms must be a list of"),
        ({"instances_from": "dev databases"}, "instances_from must be a dotted config key"),
        ({"instances_from": "dev.databases"}, "instances_from needs {name}"),
        ({"oom_score_adjust": 100, "restart": "always"}, "unknown key(s) oom_score_adjust, restart"),
    ],
)
def test_bad_service_files(env, alpha, change, needle):
    d = dict(DAEMON)
    d.update(change)
    with pytest.raises(ValueError, match=None) as e:
        cs.parse(d, plugin(env, alpha), "x.json")
    assert needle in str(e.value) and "roommates-alpha/services/x.json" in str(e.value)


def test_load_reports_problems_and_clashes(env, alpha):
    with open(os.path.join(alpha, "services", "broken.json"), "w") as fh:
        fh.write("{nope")
    other = env.make_plugin("roommates-beta", "1.0.0", clis=("alpha-server",), services={"dup.json": DAEMON})
    env.install("roommates-beta", other)
    services, problems = cs.load(cp.discover())
    assert sorted(s.name for s in services) == ["roommates-alpha-db", "roommates-alpha-server", "roommates-alpha-sweep"]
    assert any("roommates-alpha/services/broken.json" in p for p in problems)
    assert "roommates-beta: service roommates-alpha-server is already defined by roommates-alpha" in problems


def test_instances(env, alpha):
    svc = cs.parse(PER_DB, plugin(env, alpha), "per-db.json")
    assert svc.instances({}) == []
    assert svc.instances({"dev": {"databases": [{"name": "app-dev"}, {"name": "app.test_2"}]}}) == ["app-dev", "app.test_2"]
    for bad, msg in (
        ([{"name": "has space"}], "entry 1 needs name"),
        ([{"port": 1}], "entry 1 needs name"),
        ([{"name": "a"}, {"name": "a"}], "two entries named 'a'"),
        ({"name": "a"}, "must be an array of tables"),
    ):
        with pytest.raises(ValueError, match=msg):
            svc.instances({"dev": {"databases": bad}})


def test_select(env, alpha):
    services, _ = cs.load(cp.discover())
    assert [s.name for s in cs.select(services, ["alpha-sweep", "roommates-alpha-sweep", "alpha-server"])] == [
        "roommates-alpha-sweep",
        "roommates-alpha-server",
    ]
    with pytest.raises(ValueError, match="no service named 'nope'"):
        cs.select(services, ["nope"])


# ---------------------------------------------------------------------------------------------
# rendering (snapshots)
# ---------------------------------------------------------------------------------------------


def test_sd_quote():
    assert cs.sd_quote("/a/b-c") == "/a/b-c"
    assert cs.sd_quote("100%") == "100%%"
    assert cs.sd_quote("$HOME") == '"$$HOME"'
    assert cs.sd_quote("two words") == '"two words"'
    assert cs.sd_quote('say "hi"\\') == '"say \\"hi\\"\\\\"'
    assert cs.sd_quote("{name}") == "%i"


def test_service_path_drops_plugin_folders(env):
    cache_bin = os.path.join(env.plugins_root, "cache", "roommates", "roommates-alpha", "1.0.0", "bin")
    os.makedirs(cache_bin)
    got = cs.service_path("/sh/bin", f"/opt/x:{cache_bin}:relative:/opt/x:/has $dollar:/usr/bin")
    assert got == "/sh/bin:/opt/x:/usr/bin:/usr/local/bin:/bin"


def test_systemd_daemon_unit_snapshot(env, alpha):
    svc = cs.parse(DAEMON, plugin(env, alpha), os.path.join(alpha, "services", "server.json"))
    units = cs.systemd_units(svc, "/sh/bin", "/sh/bin:/usr/bin")
    assert units == {
        "roommates-alpha-server.service": """\
# roommates-service: written by `roommates services install` from roommates-alpha/services/server.json.
# Remove it with `roommates services uninstall roommates-alpha-server`. Edits here are overwritten on the next install.
[Unit]
Description=roommates: Shared alpha server
StartLimitIntervalSec=60
StartLimitBurst=10

[Service]
Type=simple
ExecStart=/sh/bin/alpha-server --port 0
Environment=PATH=/sh/bin:/usr/bin
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
"""
    }
    assert cs.systemd_targets(svc, []) == ["roommates-alpha-server.service"]


def test_systemd_timer_snapshot(env, alpha):
    svc = cs.parse(TIMER, plugin(env, alpha), "sweep.json")
    units = cs.systemd_units(svc, "/sh/bin", "/usr/bin")
    head = (
        "# roommates-service: written by `roommates services install` from roommates-alpha/services/sweep.json.\n"
        "# Remove it with `roommates services uninstall roommates-alpha-sweep`. Edits here are overwritten on the next install.\n"
    )
    assert units["roommates-alpha-sweep.service"] == head + (
        "[Unit]\nDescription=roommates: Sweep alpha things\n\n"
        "[Service]\nType=oneshot\nExecStart=/sh/bin/alpha-sweep --quiet\nEnvironment=PATH=/usr/bin\nEnvironment=PYTHONUNBUFFERED=1\n"
    )
    assert units["roommates-alpha-sweep.timer"] == head + (
        "[Unit]\nDescription=roommates timer (every 1800 s): Sweep alpha things\n\n"
        "[Timer]\nOnActiveSec=60s\nOnUnitActiveSec=1800s\nAccuracySec=60s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    assert cs.systemd_targets(svc, []) == ["roommates-alpha-sweep.timer"]


def test_systemd_template_snapshot(env, alpha):
    svc = cs.parse(PER_DB, plugin(env, alpha), "per-db.json")
    units = cs.systemd_units(svc, "/sh/bin", "/usr/bin")
    assert list(units) == ["roommates-alpha-db@.service"]
    text = units["roommates-alpha-db@.service"]
    assert "Description=roommates: One alpha server per database (%i)\n" in text
    assert 'ExecStart=/sh/bin/alpha-server --db %i --label "db %i 100%%"\n' in text
    assert cs.systemd_targets(svc, ["app-dev", "b"]) == ["roommates-alpha-db@app-dev.service", "roommates-alpha-db@b.service"]


def test_launchd_plist_snapshot(env, alpha):
    svc = cs.parse(TIMER, plugin(env, alpha), "sweep.json")
    data = plistlib.loads(cs.launchd_plist(svc, "/sh/bin", "/sh/bin:/usr/bin"))
    log = os.path.join(rc.cache_dir(), "alpha-sweep.log")
    assert data == {
        "Label": "dev.roommates.alpha-sweep",
        "ProgramArguments": ["/sh/bin/alpha-sweep", "--quiet"],
        "EnvironmentVariables": {"PATH": "/sh/bin:/usr/bin", "PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "StartInterval": 1800,
    }
    daemon = plistlib.loads(cs.launchd_plist(cs.parse(PER_DB, plugin(env, alpha), "p.json"), "/sh/bin", "/usr/bin", "app-dev"))
    assert daemon["Label"] == "dev.roommates.alpha-db.app-dev"
    assert daemon["KeepAlive"] is True and "StartInterval" not in daemon
    assert daemon["ProgramArguments"] == ["/sh/bin/alpha-server", "--db", "app-dev", "--label", "db app-dev 100%"]
    text = cs.launchd_plist(svc, "/sh/bin", "/usr/bin").decode()
    assert text.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist')


# ---------------------------------------------------------------------------------------------
# install / uninstall / status through the CLI (Linux, fake systemctl)
# ---------------------------------------------------------------------------------------------


def test_list(env, alpha, cli, linux):
    env.write_config('[[dev.databases]]\nname = "app-dev"\n')
    code, out, _ = cli("services", "list")
    assert code == 0
    assert "roommates-alpha-sweep  [roommates-alpha]  timer, every 1800 s" in out
    assert "roommates-alpha-server  [roommates-alpha]  daemon, kept running" in out
    assert "one per [[dev.databases]]: app-dev" in out
    code, out, _ = cli("services", "list", "--json")
    assert '"name": "roommates-alpha-db"' in out and '"instances": [\n      "app-dev"\n    ]' in out


def test_install_needs_names(env, alpha, cli, linux):
    code, _, err = cli("services", "install")
    assert code == 1 and "name the services to install" in err
    code, _, err = cli("services", "install", "nope")
    assert code == 1 and "no service named 'nope'" in err
    assert env.calls() == []


def test_install_dry_run_writes_and_runs_nothing(env, alpha, cli, linux):
    code, out, _ = cli("services", "install", "alpha-sweep", "--dry-run")
    assert code == 0
    assert "would write ~/.config/systemd/user/roommates-alpha-sweep.service:" in out
    assert "would write ~/.config/systemd/user/roommates-alpha-sweep.timer:" in out
    assert f"    ExecStart={env.bin_dir}/alpha-sweep --quiet" in out
    assert "would run: systemctl --user daemon-reload" in out
    assert "would run: systemctl --user enable --now roommates-alpha-sweep.timer" in out
    assert "doesn't exist yet; run `roommates link` first" in out
    assert not os.path.exists(env.unit_dir)
    assert env.calls() == []


def test_install_then_reinstall(env, alpha, cli, linux):
    cli("link")
    code, out, err = cli("services", "install", "alpha-sweep", "alpha-server")
    assert code == 0, err
    assert sorted(os.listdir(env.unit_dir)) == [
        "roommates-alpha-server.service",
        "roommates-alpha-sweep.service",
        "roommates-alpha-sweep.timer",
    ]
    for f in os.listdir(env.unit_dir):
        assert oct(os.stat(os.path.join(env.unit_dir, f)).st_mode & 0o777) == "0o644"
    assert env.calls() == [
        "systemctl --user daemon-reload",
        "systemctl --user enable --now roommates-alpha-sweep.timer roommates-alpha-server.service",
        "systemctl --user try-restart roommates-alpha-sweep.timer roommates-alpha-server.service",
    ]
    with open(os.path.join(env.unit_dir, "roommates-alpha-server.service")) as fh:
        assert f"ExecStart={env.bin_dir}/alpha-server --port 0\n" in fh.read()
    open(env.log, "w").close()
    cli("services", "install", "alpha-sweep", "alpha-server")
    assert env.calls() == ["systemctl --user enable --now roommates-alpha-sweep.timer roommates-alpha-server.service"]


def test_install_failure_exits_1(env, alpha, cli, linux):
    env.fail_on("enable --now")
    code, out, err = cli("services", "install", "alpha-server")
    assert code == 1
    assert "fake failure" in out and "install stopped at the failed command" in err


def test_instances_follow_the_config(env, alpha, cli, linux):
    code, out, _ = cli("services", "install", "alpha-db")
    assert "skip roommates-alpha-db: no [[dev.databases]] entries" in out
    env.write_config('[[dev.databases]]\nname = "app-dev"\n\n[[dev.databases]]\nname = "app-test"\n')
    cli("services", "install", "alpha-db")
    assert os.listdir(env.unit_dir) == ["roommates-alpha-db@.service"]
    assert "systemctl --user enable --now roommates-alpha-db@app-dev.service roommates-alpha-db@app-test.service" in env.calls()
    # what `enable` would have linked
    wants = os.path.join(env.unit_dir, "default.target.wants")
    os.makedirs(wants)
    for u in ("roommates-alpha-db@app-dev.service", "roommates-alpha-db@app-test.service"):
        os.symlink("../roommates-alpha-db@.service", os.path.join(wants, u))
    env.write_config('[[dev.databases]]\nname = "app-dev"\n')
    open(env.log, "w").close()
    cli("services", "install", "alpha-db")
    assert env.calls() == [
        "systemctl --user disable --now roommates-alpha-db@app-test.service",
        "systemctl --user enable --now roommates-alpha-db@app-dev.service",
    ]


def test_platform_filter(env, cli, linux):
    path = env.make_plugin("roommates-alpha", "1.0.0", clis=("alpha-sweep",), services={"mac.json": dict(TIMER, platforms=["macos"])})
    env.install("roommates-alpha", path)
    code, out, _ = cli("services", "install", "--all")
    assert "skip roommates-alpha-sweep: not offered on linux (platforms: macos)" in out
    assert "nothing to do" in out


def test_status(env, alpha, cli, linux):
    cli("services", "install", "alpha-sweep", "alpha-server")
    env.unit_state("roommates-alpha-sweep.timer", "enabled", "active")
    env.unit_state("roommates-alpha-server.service", "disabled", "inactive")
    code, out, _ = cli("services", "status")
    assert code == 0
    lines = {ln.split()[0]: ln.split() for ln in out.splitlines()[1:]}
    assert lines["roommates-alpha-sweep.timer"][1:] == ["timer", "yes", "yes", "yes"]
    assert lines["roommates-alpha-server.service"][1:] == ["daemon", "yes", "no", "no"]
    assert lines["roommates-alpha-db@.service"][1:] == ["daemon", "no", "-", "-"]


def test_uninstall_all_works_after_the_plugin_is_gone(env, alpha, cli, linux):
    env.write_config('[[dev.databases]]\nname = "app-dev"\n')
    cli("services", "install", "--all")
    wants = os.path.join(env.unit_dir, "default.target.wants")
    os.makedirs(wants)
    os.symlink("../roommates-alpha-db@.service", os.path.join(wants, "roommates-alpha-db@app-dev.service"))
    foreign = os.path.join(env.unit_dir, "roommates-mine.service")
    with open(foreign, "w") as fh:
        fh.write("[Unit]\nDescription=a unit roommates didn't write\n")
    env.uninstall("roommates-alpha")
    code, out, _ = cli("services", "status")
    assert "(its plugin is gone)" in out
    open(env.log, "w").close()
    code, out, _ = cli("services", "uninstall", "--all", "--dry-run")
    assert "would delete ~/.config/systemd/user/roommates-alpha-sweep.timer" in out
    assert env.calls() == []
    code, out, _ = cli("services", "uninstall", "--all")
    assert code == 0
    assert sorted(os.listdir(env.unit_dir)) == ["default.target.wants", "roommates-mine.service"]
    calls = env.calls()
    assert calls[0].startswith("systemctl --user disable --now ")
    assert {"roommates-alpha-sweep.timer", "roommates-alpha-server.service", "roommates-alpha-db@app-dev.service"} <= set(calls[0].split())
    assert calls[1] == "systemctl --user daemon-reload"
    assert calls[2].startswith("systemctl --user reset-failed ")
    code, out, _ = cli("services", "uninstall", "--all")
    assert "nothing to do" in out


def test_uninstall_by_name(env, alpha, cli, linux):
    cli("services", "install", "alpha-sweep", "alpha-server")
    code, _, err = cli("services", "uninstall", "alpha-db")
    assert code == 1 and "roommates-alpha-db isn't installed" in err
    code, out, _ = cli("services", "uninstall", "alpha-sweep")
    assert code == 0
    assert sorted(os.listdir(env.unit_dir)) == ["roommates-alpha-server.service"]


def test_wsl_without_systemd(env, alpha, cli, monkeypatch):
    monkeypatch.setattr(rc, "platform_name", lambda: "wsl")
    monkeypatch.setattr(cs, "systemd_booted", lambda: False)
    for args in (("install", "alpha-sweep"), ("status",)):
        code, out, err = cli("services", *args)
        assert code == 1
        assert "systemd=true" in err and "wsl.exe --shutdown" in err and "[boot]" in err
    assert not os.path.exists(env.unit_dir) and env.calls() == []
    code, out, _ = cli("services", "list")
    assert code == 0  # listing needs no service manager


def test_linux_without_systemd(env, alpha, cli, monkeypatch):
    monkeypatch.setattr(rc, "platform_name", lambda: "linux")
    monkeypatch.setattr(cs, "systemd_booted", lambda: False)
    code, _, err = cli("services", "install", "alpha-sweep")
    assert code == 1 and "systemd isn't running here" in err


@pytest.mark.parametrize("plat", ["linux", "wsl"])
def test_dry_run_without_systemd_still_shows_the_units(env, alpha, cli, monkeypatch, plat):
    """The setup skill shows the unit files before asking; that works in a container or a WSL
    distro without systemd too, followed by why they wouldn't run."""
    monkeypatch.setattr(rc, "platform_name", lambda: plat)
    monkeypatch.setattr(cs, "systemd_booted", lambda: False)
    code, out, err = cli("services", "install", "--all", "--dry-run")
    assert code == 0, err
    assert "roommates-alpha-sweep.timer" in out and "ExecStart=" in out
    assert "note: systemd isn't running" in out
    assert not os.path.exists(env.unit_dir) and env.calls() == []
    code, out, err = cli("services", "uninstall", "--all", "--dry-run")
    assert code == 0 and "nothing to do" in out and "note: systemd isn't running" in out


def test_uninstall_all_without_systemd_and_nothing_installed(env, alpha, cli, monkeypatch):
    monkeypatch.setattr(rc, "platform_name", lambda: "linux")
    monkeypatch.setattr(cs, "systemd_booted", lambda: False)
    code, out, _ = cli("services", "uninstall", "--all")
    assert code == 0 and "nothing to do" in out
    os.makedirs(env.unit_dir)
    with open(os.path.join(env.unit_dir, "roommates-alpha-sweep.timer"), "w") as fh:
        fh.write(cs.MARK + "\n")
    code, _, err = cli("services", "uninstall", "--all")
    assert code == 1 and "systemd isn't running here" in err  # files there, but nothing can stop them


# ---------------------------------------------------------------------------------------------
# macOS (fake launchctl)
# ---------------------------------------------------------------------------------------------


def test_macos_install_status_uninstall(env, alpha, cli, macos):
    env.write_config('[[dev.databases]]\nname = "app-dev"\n')
    agents = os.path.join(env.home, "Library", "LaunchAgents")
    uid = os.getuid()
    code, out, _ = cli("services", "install", "alpha-sweep", "alpha-db", "--dry-run")
    assert "would write ~/Library/LaunchAgents/dev.roommates.alpha-sweep.plist:" in out
    assert f"would run: launchctl bootstrap gui/{uid} {agents}/dev.roommates.alpha-db.app-dev.plist" in out
    assert not os.path.exists(agents) and env.calls() == []

    code, out, err = cli("services", "install", "alpha-sweep", "alpha-db")
    assert code == 0, err
    assert sorted(os.listdir(agents)) == ["dev.roommates.alpha-db.app-dev.plist", "dev.roommates.alpha-sweep.plist"]
    assert env.calls() == [
        f"launchctl enable gui/{uid}/dev.roommates.alpha-sweep",
        f"launchctl bootout gui/{uid}/dev.roommates.alpha-sweep",
        f"launchctl bootstrap gui/{uid} {agents}/dev.roommates.alpha-sweep.plist",
        f"launchctl enable gui/{uid}/dev.roommates.alpha-db.app-dev",
        f"launchctl bootout gui/{uid}/dev.roommates.alpha-db.app-dev",
        f"launchctl bootstrap gui/{uid} {agents}/dev.roommates.alpha-db.app-dev.plist",
    ]
    code, out, _ = cli("services", "status")
    assert "dev.roommates.alpha-sweep" in out

    open(env.log, "w").close()
    code, out, _ = cli("services", "uninstall", "--all")
    assert code == 0 and os.listdir(agents) == []
    assert f"launchctl bootout gui/{uid}/dev.roommates.alpha-db.app-dev" in env.calls()


# ---------------------------------------------------------------------------------------------
# doctor checks
# ---------------------------------------------------------------------------------------------


def test_doctor_service_checks(env, alpha, cli, linux):
    plugins = cp.discover()
    services, problems = cs.load(plugins)
    got = cs.check(services, problems, {}, env.bin_dir)
    assert got == [("ok", "services", "not installed (optional): roommates-alpha-db, roommates-alpha-server, roommates-alpha-sweep")]
    cli("services", "install", "alpha-sweep", "alpha-server")
    got = dict(((c, lv), d) for lv, c, d in cs.check(services, problems, {}, env.bin_dir))
    assert "runs ~/.local/bin/alpha-sweep, which is missing (roommates link)" in got[("service roommates-alpha-sweep.timer", "fail")]
    cli("link")
    env.unit_state("roommates-alpha-sweep.timer", "enabled", "active")
    env.unit_state("roommates-alpha-server.service", "enabled", "failed")
    got = dict(((c, lv), d) for lv, c, d in cs.check(services, problems, {}, env.bin_dir))
    assert got[("service roommates-alpha-sweep.timer", "ok")] == "installed, enabled, scheduled"
    assert got[("service roommates-alpha-server.service", "fail")] == "enabled but not running"
    env.unit_state("roommates-alpha-server.service", "disabled", "inactive")
    got = dict(((c, lv), d) for lv, c, d in cs.check(services, problems, {}, env.bin_dir))
    assert "installed but not enabled" in got[("service roommates-alpha-server.service", "warn")]


def test_foreign_file_at_the_shim_path(env, alpha, cli, linux):
    os.makedirs(env.bin_dir)
    with open(os.path.join(env.bin_dir, "alpha-sweep"), "w") as fh:
        fh.write("#!/bin/sh\necho my own\n")
    code, out, _ = cli("services", "install", "alpha-sweep", "--dry-run")
    assert "~/.local/bin/alpha-sweep isn't a roommates shim; roommates-alpha-sweep will run that file instead of roommates-alpha's" in out
    cli("services", "install", "alpha-sweep")
    services, problems = cs.load(cp.discover())
    got = {(c, lv): d for lv, c, d in cs.check(services, problems, {}, env.bin_dir)}
    assert "isn't a roommates shim" in got[("service roommates-alpha-sweep.timer", "warn")]
