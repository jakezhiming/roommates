"""Tests for scripts/check: step selection and finding scripts by their #! line."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "check")


def _load():
    loader = importlib.machinery.SourceFileLoader("check_script", SCRIPT)
    spec = importlib.util.spec_from_loader("check_script", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ck = _load()


def make_tree(base):
    files = {
        "bin/tool-sh": "#!/usr/bin/env bash\necho hi\n",
        "bin/tool-binsh": "#!/bin/sh\necho hi\n",
        "bin/tool-py": "#!/usr/bin/env python3\nprint(1)\n",
        "bin/tool-zsh": "#!/usr/bin/env zsh\necho hi\n",
        "scripts/helper.py": "#!/usr/bin/env python3\nprint(1)\n",
        "notes.txt": "a #! line only counts first:\n#!/bin/bash\n",
        "node_modules/x/run": "#!/bin/sh\n",
        "empty": "",
    }
    for rel, text in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_finds_shell_and_python_scripts_by_shebang(tmp_path, monkeypatch):
    make_tree(tmp_path)
    monkeypatch.setattr(ck, "ROOT", str(tmp_path))
    files = ck.repo_files()
    assert "node_modules/x/run" not in files
    assert ck.shell_scripts(files) == ["bin/tool-binsh", "bin/tool-sh"]
    # helper.py is linted by ruff anyway; only extensionless CLIs need naming
    assert ck.python_scripts(files) == ["bin/tool-py"]


def test_shellcheck_ok_when_no_scripts(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x = 1\n")
    monkeypatch.setattr(ck, "ROOT", str(tmp_path))
    assert ck.step_shellcheck(None) == ("ok", "no shell scripts")


def test_node_step_skips_without_package_json(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "ROOT", str(tmp_path))
    status, detail = ck.step_node(None)
    assert status == "skip"
    assert "package.json" in detail


def run(*args):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)


def test_unknown_step_is_a_usage_error():
    out = run("--only", "nope")
    assert out.returncode == 2
    assert "unknown step(s) nope" in out.stderr


def test_help_lists_steps_and_exit_codes():
    out = run("--help")
    assert out.returncode == 0
    for name in ck.STEPS:
        assert name in out.stdout
    assert "Exit codes" in out.stdout


def test_summary_and_exit_code(monkeypatch, capsys):
    monkeypatch.setitem(ck.RUNNERS, "sync-common", lambda a: ("ok", ""))
    monkeypatch.setitem(ck.RUNNERS, "check-links", lambda a: ("fail", "2 broken"))
    assert ck.main(["--only", "sync-common,check-links"]) == 1
    out = capsys.readouterr().out
    assert "ok    sync-common" in out
    assert "fail  check-links" in out
    assert "failed: check-links" in out
    assert ck.main(["--only", "sync-common,check-links", "--skip", "check-links"]) == 0
