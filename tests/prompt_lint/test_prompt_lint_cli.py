"""The prompt-budget command line: output modes, exit codes, and the doc's example output."""

import json
import os
import re
import sys


def test_help(env):
    r = env.run("--help")
    assert r.returncode == 0
    assert "Examples:" in r.stdout and "Exit codes:" in r.stdout and "prompt-budget --quiet" in r.stdout
    assert "C:\\Users\\<name>" in r.stdout  # home-path matches Windows home paths too


def test_clean_setup_exits_0(env):
    env.write(env.path(".claude/CLAUDE.md"), "- Keep answers short.\n")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert "~/.claude/CLAUDE.md" in r.stdout and "Everything is within budget." in r.stdout
    q = env.run("--quiet")
    assert q.returncode == 0 and q.stdout == ""


def test_over_budget_exits_1_and_quiet_lists_it(env):
    env.write(env.path(".claude/CLAUDE.md"), "x" * 11000 + "\n")
    r = env.run("--quiet")
    assert r.returncode == 1
    lines = r.stdout.splitlines()
    assert lines[0].startswith("over  user CLAUDE.md  ~/.claude/CLAUDE.md  11,001 / 10,240 B")
    assert lines[-1] == "1 over budget, 1 warning."  # the 11,000-character line is also a long-line warning


def test_warnings_need_strict_to_fail(env):
    env.skill(env.path(".claude/skills/x"), "x", description="Deploys the app.")
    assert env.run().returncode == 0
    assert env.run("--strict").returncode == 1
    assert env.run("--strict", "--skip", "no-trigger").returncode == 0


def test_json_output(env):
    proj = env.demo()
    rep, code = env.run_json(proj)
    assert code == 1
    assert rep["project"] == "~/code/demo-app" and rep["token_estimate"] == "bytes / 4"
    assert set(rep["totals"]) >= {"always_loaded_bytes", "skill_listing_chars", "total", "total_budget", "total_status"}
    item = rep["items"][0]
    assert set(item) >= {"kind", "what", "path", "loads", "bytes", "tokens", "size", "unit", "budget", "status", "note"}
    assert "abs" not in item and not any(k.startswith("_") for k in item)
    assert all(f.keys() >= {"rule", "level", "where", "message", "fix"} for f in rep["findings"])
    assert env.home not in json.dumps(rep)  # paths are shown with ~


def test_project_argument_and_cwd(env):
    proj = env.demo()
    a = env.run(proj)
    b = env.run(cwd=proj)
    assert a.stdout == b.stdout and a.returncode == b.returncode == 1


def test_usage_errors_exit_2(env):
    assert env.run(str(env.tmp / "missing")).returncode == 2
    assert env.run("--json", "--quiet").returncode == 2
    r = env.run("--skip", "nope")
    assert r.returncode == 2 and "unknown rule 'nope'" in r.stderr
    env.write(env.config, "[prompt_lint\n")
    r = env.run()
    assert r.returncode == 2 and r.stderr.startswith("prompt-budget: config ")
    env.set_config("user_max_bytes = 'lots'\n")
    r = env.run()
    assert r.returncode == 2 and "user_max_bytes must be a whole number" in r.stderr


def test_missing_config_is_fine(env):
    os.remove(env.config)
    assert env.run(str(env.tmp)).returncode == 0  # nothing to load and no managed file under tmp


def test_doc_example_matches_the_fixture(env):
    """docs/modules/prompt-lint.md shows the output for the synthetic setup in conftest.
    If this fails after a change to the output, regenerate the block with:
      uv run --no-project --with pytest python tests/prompt_lint/test_prompt_lint_cli.py"""
    proj = env.demo()
    out = _doc_output(env, proj)
    with open(env.DOC, encoding="utf-8") as fh:
        doc = fh.read()
    m = re.search(r"<!-- example-output -->\n```text\n\$ prompt-budget\n(.*?)```\n", doc, re.S)
    assert m, "example block missing from the doc"
    assert m.group(1) == out


def _doc_output(env, proj):
    # The memory folder name spells out the (temporary) home path; show it as the doc's ~.
    return env.run(proj).stdout.replace(env.pb.project_slug(env.home), "-home-me")


if __name__ == "__main__":  # print the doc example (see test_doc_example_matches_the_fixture)
    import tempfile

    class _MP:
        def setenv(self, k, v):
            os.environ[k] = v

        def delenv(self, k, raising=False):
            os.environ.pop(k, None)

    import pathlib

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import conftest

    with tempfile.TemporaryDirectory() as tmp:
        e = conftest.Env(pathlib.Path(tmp), _MP())
        sys.stdout.write(_doc_output(e, e.demo()))
