"""Tests for scripts/check: step selection, finding scripts by their #! line, and which --strict
validator warnings fail."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import types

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


BIN_WARNING = {
    "path": "bin",
    "message": (
        "claude.ai refuses a plugin with files in its bin/ folder, though Claude Code loads it. "
        "To publish there, move the files to another folder and run them by path."
    ),
    "code": None,
}


def report(*warnings, errors=()):
    """A `claude plugin validate --strict --json` report shaped like Claude Code 2.1.336's."""
    return {
        "success": False,
        "manifest": {"errors": [], "warnings": []},
        "contents": [{"errors": list(errors), "warnings": list(warnings)}],
    }


def test_strict_accepts_only_the_bin_folder_warning():
    assert ck.strict_problems(report(BIN_WARNING)) == []
    other_bin = {"path": "bin", "message": "bin/browser-up is not executable", "code": None}
    assert ck.strict_problems(report(BIN_WARNING, other_bin)) == ["warning bin: bin/browser-up is not executable"]
    field = {"path": "homepage", "message": "Unrecognized field", "code": None}
    assert ck.strict_problems(report(field)) == ["warning homepage: Unrecognized field"]
    assert ck.strict_problems(report(BIN_WARNING, errors=[{"path": "name", "message": "Required"}])) == ["error name: Required"]


def test_validate_strict_falls_back_to_the_json_report(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(ck, "sh", lambda cmd, cwd=ck.ROOT: calls.append(cmd) or 1)
    answer = {"report": report(BIN_WARNING)}
    monkeypatch.setattr(ck.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=json.dumps(answer["report"]), returncode=1))
    assert ck.validate_strict("plugins/roommates-dev") is True
    assert "accepted bin/ one" in capsys.readouterr().out
    answer["report"] = report(BIN_WARNING, {"path": "x", "message": "y"})
    assert ck.validate_strict("plugins/roommates-dev") is False
    answer["report"] = {}
    assert ck.validate_strict("plugins/roommates-dev") is False
    monkeypatch.setattr(ck.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout="not json", returncode=1))
    assert ck.validate_strict("plugins/roommates-dev") is False
    monkeypatch.setattr(ck, "sh", lambda cmd, cwd=ck.ROOT: 0)
    assert ck.validate_strict("plugins/roommates-dev") is True
