"""Fixtures for the core plugin's tests.

Every test runs with a temp HOME and XDG dirs, and a fake bin folder first on PATH holding
`systemctl`, `launchctl` and `claude` stand-ins that only log their arguments, so nothing here
can reach the real service manager or Claude Code. Fixture plugins are made under the fake
`~/.claude/plugins/cache/roommates/<name>/<version>/` with invented names.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates")
CLI = os.path.join(PLUGIN, "bin", "roommates")
for _d in (os.path.join(PLUGIN, "core"), os.path.join(PLUGIN, "lib")):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import core_plugins  # noqa: E402
import roommates_common as rc  # noqa: E402

FAKE_TOOL = """#!/bin/sh
echo "$(basename "$0") $*" >> "{log}"
if [ -f "{state}/fail" ] && printf '%s\\n' "$*" | grep -qF -f "{state}/fail"; then
  echo "fake failure" >&2
  exit 1
fi
if [ "$(basename "$0")" = claude ]; then
  echo "9.9.9 (Claude Code)"
elif [ "$(basename "$0")" = systemctl ] && [ "$1" = --user ]; then
  case "$2" in
    is-enabled|is-active)
      verb=$2
      shift 2
      for u in "$@"; do
        if [ -f "{state}/$u.$verb" ]; then cat "{state}/$u.$verb"; else echo unknown; fi
      done ;;
  esac
fi
exit 0
"""


def write_exe(path, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Env:
    """The fake machine: paths, a plugin factory and the fake tools' call log."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.home = str(tmp_path / "home")
        self.claude = os.path.join(self.home, ".claude")
        self.plugins_root = os.path.join(self.claude, "plugins")
        self.codex_plugins = os.path.join(self.home, ".codex", "plugins")
        self.fakebin = str(tmp_path / "fakebin")
        self.log = str(tmp_path / "calls.log")
        self.state = str(tmp_path / "unit-state")
        self.config = os.path.join(self.home, ".config", "roommates", "config.toml")
        self.bin_dir = os.path.join(self.home, ".local", "bin")
        self.unit_dir = os.path.join(self.home, ".config", "systemd", "user")
        self.installed: dict = {}
        os.makedirs(self.state)
        os.makedirs(self.home)
        for tool in ("systemctl", "launchctl", "claude"):
            write_exe(os.path.join(self.fakebin, tool), FAKE_TOOL.format(log=self.log, state=self.state))

    write_exe = staticmethod(write_exe)

    @property
    def vars(self) -> dict:
        return {
            "HOME": self.home,
            "XDG_CONFIG_HOME": os.path.join(self.home, ".config"),
            "XDG_STATE_HOME": os.path.join(self.home, ".local", "state"),
            "XDG_CACHE_HOME": os.path.join(self.home, ".cache"),
            "XDG_DATA_HOME": os.path.join(self.home, ".local", "share"),
            "PATH": f"{self.fakebin}{os.pathsep}/usr/bin{os.pathsep}/bin",
        }

    def subprocess_env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ROOMMATES_", "CLAUDE_", "XDG_", "CODEX_"))}
        env.update(self.vars)
        env.update(extra)
        return env

    def calls(self) -> list:
        try:
            with open(self.log, encoding="utf-8") as fh:
                return fh.read().splitlines()
        except FileNotFoundError:
            return []

    def unit_state(self, unit: str, enabled: str = "enabled", active: str = "active") -> None:
        """What the fake systemctl answers to `is-enabled` and `is-active` for this unit."""
        for verb, answer in (("is-enabled", enabled), ("is-active", active)):
            with open(os.path.join(self.state, f"{unit}.{verb}"), "w", encoding="utf-8") as fh:
                fh.write(answer + "\n")

    def fail_on(self, text: str) -> None:
        """Make the fake tools exit 1 when their arguments contain `text`."""
        with open(os.path.join(self.state, "fail"), "a", encoding="utf-8") as fh:
            fh.write(text + "\n")

    def make_plugin(
        self,
        name: str,
        version: str = "1.0.0",
        clis: tuple = (),
        services: dict | None = None,
        example: str | None = None,
        doctor: str | None = None,
        market: str = "roommates",
        root: str | None = None,
    ) -> str:
        """A fixture plugin folder. `clis` print their name and argv; `doctor` is Python source."""
        path = os.path.join(root or os.path.join(self.plugins_root, "cache", market, name), version)
        os.makedirs(os.path.join(path, ".claude-plugin"), exist_ok=True)
        with open(os.path.join(path, ".claude-plugin", "plugin.json"), "w", encoding="utf-8") as fh:
            json.dump({"name": name, "version": version}, fh)
        for cli in clis:
            write_exe(
                os.path.join(path, "bin", cli),
                f'#!/bin/sh\necho "{name} {version} {cli} $*"\n',
            )
        for fname, svc in (services or {}).items():
            os.makedirs(os.path.join(path, "services"), exist_ok=True)
            with open(os.path.join(path, "services", fname), "w", encoding="utf-8") as fh:
                fh.write(svc if isinstance(svc, str) else json.dumps(svc))
        if example is not None:
            with open(os.path.join(path, "config.example.toml"), "w", encoding="utf-8") as fh:
                fh.write(textwrap.dedent(example).lstrip("\n"))
        if doctor is not None:
            with open(os.path.join(path, "doctor.py"), "w", encoding="utf-8") as fh:
                fh.write(textwrap.dedent(doctor).lstrip("\n"))
        return path

    def make_codex_plugin(self, name: str, version: str = "1.0.0", **kw) -> str:
        """A plugin as `codex plugin add` leaves it: $CODEX_HOME/plugins/cache/<market>/<name>/<version>/."""
        market = kw.pop("market", "roommates")
        return self.make_plugin(name, version, root=os.path.join(self.codex_plugins, "cache", market, name), **kw)

    def install(self, name: str, path: str, scope: str = "user", market: str = "roommates", **fields) -> None:
        """Record `path` as the install of name@market in installed_plugins.json."""
        entry = {"scope": scope, "installPath": path, "version": os.path.basename(path), "lastUpdated": "2026-01-01T00:00:00.000Z"}
        entry.update(fields)
        self.installed.setdefault(f"{name}@{market}", [])
        self.installed[f"{name}@{market}"] = [e for e in self.installed[f"{name}@{market}"] if e["scope"] != scope] + [entry]
        self.write_installed()

    def uninstall(self, name: str, market: str = "roommates") -> None:
        self.installed.pop(f"{name}@{market}", None)
        self.write_installed()

    def write_installed(self) -> None:
        os.makedirs(self.plugins_root, exist_ok=True)
        with open(os.path.join(self.plugins_root, "installed_plugins.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "plugins": self.installed}, fh, indent=2)

    def write_config(self, text: str) -> None:
        os.makedirs(os.path.dirname(self.config), exist_ok=True)
        with open(self.config, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(text).lstrip("\n"))
        rc._config_cache.clear()

    def run(self, *args, timeout: float = 60, **extra) -> subprocess.CompletedProcess:
        """The real CLI in a subprocess, under this fake machine."""
        return subprocess.run(
            [sys.executable, CLI, *args], capture_output=True, text=True, env=self.subprocess_env(**extra), timeout=timeout, check=False
        )


@pytest.fixture
def env(tmp_path, monkeypatch) -> Env:
    e = Env(tmp_path)
    for k, v in e.vars.items():
        monkeypatch.setenv(k, v)
    for k in (
        "ROOMMATES_CONFIG",
        "ROOMMATES_SECRETS",
        "ROOMMATES_DISABLE",
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_PID",
        "CLAUDE_CODE_SESSION_ID",
        "CODEX_HOME",
        "VISUAL",
        "EDITOR",
    ):
        monkeypatch.delenv(k, raising=False)
    rc._config_cache.clear()
    return e


@pytest.fixture
def cli(env, capsys):
    """Call core_cli.main in-process: returns (exit code, stdout, stderr)."""
    import core_cli

    def call(*argv):
        try:
            code = core_cli.main(list(argv))
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
        out = capsys.readouterr()
        return code, out.out, out.err

    return call


__all__ = ["CLI", "PLUGIN", "ROOT", "Env", "core_plugins", "write_exe"]
