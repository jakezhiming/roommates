"""doctor.py for roommates-prompt-lint, and the plugin's own skill against its own rules."""

import os
import subprocess
import sys


def doctor(env, *args):
    run_env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "ROOMMATES_DISABLE")}
    run_env.update(env.vars)
    return subprocess.run([sys.executable, env.DOCTOR, *args], capture_output=True, text=True, cwd=env.home, env=run_env, timeout=30)


def test_doctor_clean(env):
    env.write(env.path(".claude/CLAUDE.md"), "- Keep answers short.\n")
    r = doctor(env)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert [line.split(":")[0] for line in lines] == ["ok python", "ok config", "ok budget"]
    assert "everything within budget" in lines[2] and "in ~" in lines[2]


def test_doctor_no_section_uses_defaults(env):
    os.remove(env.config)
    r = doctor(env, str(env.tmp))
    assert r.returncode == 0 and "using the defaults" in r.stdout


def test_doctor_warns_with_the_count(env):
    proj = env.demo()
    r = doctor(env, proj)
    assert r.returncode == 0  # over budget is a warning for doctor, not a failure
    budget = r.stdout.splitlines()[-1]
    assert budget.startswith("warn budget: 1 over budget (auto-memory index);")


def test_doctor_fails_on_bad_config(env):
    env.set_config("nope = 1\n")
    r = doctor(env)
    assert r.returncode == 1 and "fail config:" in r.stdout and "unknown key prompt_lint.nope" in r.stdout
    env.write(env.config, "[prompt_lint\n")
    r = doctor(env)
    assert r.returncode == 1 and "fail config:" in r.stdout


def test_doctor_help(env):
    r = doctor(env, "--help")
    assert r.returncode == 0 and "Exit codes" in r.stdout


def test_own_skill_passes_its_own_rules(env):
    # Install the plugin's skill as a user skill and lint it.
    src = os.path.join(os.path.dirname(env.CLI), "..", "skills", "prompt-lint", "SKILL.md")
    with open(src, encoding="utf-8") as fh:
        env.write(env.path(".claude/skills/prompt-lint/SKILL.md"), fh.read())
    rep = env.scan(env.home)
    assert rep["findings"] == [] and rep["items"][0]["status"] == "ok", rep["items"][0]
