"""Shared helpers for the prompt-lint tests: a fake HOME, the CLI loaded as a module, and the
synthetic setup the module doc's example output comes from.

Tests get everything through the `env` fixture (pytest runs with --import-mode=importlib, so
test files can't import this module by name)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "roommates-prompt-lint")
CLI = os.path.join(PLUGIN, "bin", "prompt-budget")
DOCTOR = os.path.join(PLUGIN, "doctor.py")
DOC = os.path.join(ROOT, "docs", "modules", "prompt-lint.md")


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("prompt_budget", CLI)
    spec = importlib.util.spec_from_loader("prompt_budget", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


pb = _load_cli()


def write(path, text=""):
    path = str(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def skill(dirpath, name=None, description="Does a thing. Use when the user asks for the thing.", body="Steps.\n", extra=""):
    fm = "---\n"
    if name is not None:
        fm += f"name: {name}\n"
    if description is not None:
        fm += f"description: {description}\n"
    fm += extra + "---\n"
    return write(os.path.join(str(dirpath), "SKILL.md"), fm + body)


class Env:
    """A fake HOME under tmp_path with its own roommates config. `cfg` is extra TOML for the
    [prompt_lint] section; the managed policy path always points into tmp_path so a real
    /etc/claude-code/CLAUDE.md on the test machine never leaks in."""

    pb = pb
    CLI, DOCTOR, DOC = CLI, DOCTOR, DOC
    write = staticmethod(write)
    skill = staticmethod(skill)

    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.home = str(tmp_path / "home")
        self.claude = os.path.join(self.home, ".claude")
        self.managed = str(tmp_path / "managed" / "CLAUDE.md")
        self.config = str(tmp_path / "config.toml")
        os.makedirs(self.claude)
        self.vars = {
            "HOME": self.home,
            "ROOMMATES_CONFIG": self.config,
            "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
            "XDG_STATE_HOME": str(tmp_path / "xdg-state"),
            "XDG_CACHE_HOME": str(tmp_path / "xdg-cache"),
            "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
        }
        for k, v in self.vars.items():
            monkeypatch.setenv(k, v)
        for k in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_PROJECT_DIR_NAME", "ROOMMATES_DISABLE"):
            monkeypatch.delenv(k, raising=False)
        self.set_config()

    def path(self, rel):
        return os.path.join(self.home, rel)

    def set_config(self, extra=""):
        write(self.config, f"[prompt_lint]\nmanaged_claude_md = '{self.managed}'\n{extra}")

    def settings(self, extra_cfg=""):
        cfg = pb.rc.parse_toml(f"[prompt_lint]\nmanaged_claude_md = '{self.managed}'\n{extra_cfg}")
        s, errors = pb.load_settings(cfg)
        assert errors == []
        return s

    def scan(self, project, extra_cfg=""):
        return pb.analyse(project, self.settings(extra_cfg))

    def run(self, *args, cwd=None):
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "ROOMMATES_DISABLE")}
        env.update(self.vars)
        return subprocess.run([sys.executable, CLI, *args], capture_output=True, text=True, cwd=cwd or self.home, env=env, timeout=30)

    def run_json(self, *args):
        r = self.run("--json", *args)
        assert r.returncode in (0, 1), r.stderr
        return json.loads(r.stdout), r.returncode


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def _by_path(report, path_suffix):
    hits = [it for it in report["items"] if it["path"].endswith(path_suffix)]
    assert len(hits) == 1, [it["path"] for it in report["items"]]
    return hits[0]


def _rules_of(report):
    return sorted(f["rule"] for f in report["findings"])


def _demo(e: Env) -> str:
    """The synthetic setup behind the example output in docs/modules/prompt-lint.md. Returns
    the project directory (~/code/demo-app)."""
    rule = "Run only the tests for what you changed, never the whole suite."
    write(
        e.path(".claude/CLAUDE.md"),
        "# My preferences\n\n"
        + "".join(f"- Preference {i}: keep answers short and lead with the result.\n" for i in range(150))
        + f"- {rule}\n",
    )
    write(e.path(".claude/rules/shell.md"), "- Quote every variable in shell scripts.\n- Prefer `rg` over `grep -r`.\n")
    project = e.path("code/demo-app")
    os.makedirs(os.path.join(project, ".git"))
    write(
        os.path.join(project, "CLAUDE.md"),
        "# demo-app\n\nRun `make dev` to start the server on port 4000.\n"
        f"- {rule}\n- Fixtures live in /home/alex/fixtures.\n\n@docs/architecture.md\n",
    )
    write(os.path.join(project, "docs", "architecture.md"), "# Architecture\n\n" + "The checkout flow calls the cart service. " * 30 + "\n")
    write(os.path.join(project, "CLAUDE.local.md"), "My sandbox account is demo@example.com.\n")
    write(os.path.join(project, ".claude", "rules", "api.md"), '---\npaths:\n  - "src/api/**"\n---\n- Validate every request body.\n')
    write(
        os.path.join(e.claude, "projects", pb.project_slug(project), "memory", "MEMORY.md"),
        "".join(f"- [Topic {i}](topic-{i}.md): one line about topic {i}\n" for i in range(45)),
    )
    skill(os.path.join(e.claude, "skills", "deploy"), "deploy", "Deploy the app to staging. Use when the user says deploy or ship it.")
    skill(os.path.join(e.claude, "skills", "notes"), "notes", "Keeps meeting notes in a folder.")
    skill(
        os.path.join(project, ".claude", "skills", "seed-db"), "seed", "Seed the local database with demo rows. Use when tests need data."
    )
    return project


Env.by_path = staticmethod(_by_path)
Env.rules_of = staticmethod(_rules_of)
Env.demo = _demo
