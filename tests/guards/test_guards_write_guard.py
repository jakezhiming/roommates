"""write-guard: opt-in rules (regex -> ask or deny), run by a wrapper that fails closed."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest
import roommates_common as rc
import write_rules as wr
from guards_helpers import PLUGIN, decision

ON = "[hooks]\nwrite-guard = true\n"
PUSH = r"""[[guards.write.rules]]
match = '\bgit\s+push\b[^;&|\n]*\b(main|master)\b'
decision = "ask"
reason = "pushes to the default branch"
"""
DROP = r"""[[guards.write.rules]]
match = '(?i)\bdrop\s+table\b'
decision = "deny"
reason = "drops a table"
"""
PUBLISH = r"""[[guards.write.rules]]
match = '\bnpm\s+publish\b'
unless = '--dry-run'
reason = "publishes a package"
"""


def bash(cmd, **extra):
    ev = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    ev.update(extra)
    return ev


def rules(text):
    return wr.load_rules(rc.parse_toml(text))


# --- the rules engine ---------------------------------------------------------------------


def test_no_rules_means_no_prompt():
    assert wr.decide(bash("git push origin main"), []) is None


@pytest.mark.parametrize(
    "cmd, want",
    [
        ("git push origin main", ("ask", "pushes to the default branch")),
        ("git push origin feature/x", None),
        ("git status && git push -u origin master", ("ask", "pushes to the default branch")),
        ("psql -c 'DROP TABLE users'", ("deny", "drops a table")),
        ("git push origin main && psql -c 'drop table t'", ("deny", "drops a table")),  # deny beats ask
        ("npm publish", ("ask", "publishes a package")),
        ("npm publish --dry-run", None),
        ("ls -la", None),
        ("cat README.md", None),
    ],
)
def test_decisions(cmd, want):
    got = wr.decide(bash(cmd), rules(PUSH + DROP + PUBLISH))
    assert (got and (got[0], got[1].replace("roommates write guard: ", ""))) == (want or None)


def test_every_matching_reason_is_listed():
    rs = rules(PUSH + PUSH.replace("pushes to the default branch", "second reason"))
    assert wr.decide(bash("git push origin main"), rs) == ("ask", "roommates write guard: pushes to the default branch; second reason")


def test_heredoc_bodies_are_matched():
    cmd = "psql -h db.example.com <<'SQL'\nDROP TABLE users;\nSQL"
    assert wr.decide(bash(cmd), rules(DROP))[0] == "deny"


def test_files_fed_to_stdin_are_matched(tmp_path):
    (tmp_path / "drop.sql").write_text("drop table users;\n")
    (tmp_path / "safe.sql").write_text("select 1;\n")
    rs = rules(DROP)
    assert wr.decide(bash("psql < drop.sql", cwd=str(tmp_path)), rs)[0] == "deny"
    assert wr.decide(bash("cat drop.sql | psql", cwd=str(tmp_path)), rs)[0] == "deny"
    assert wr.decide(bash("psql < safe.sql", cwd=str(tmp_path)), rs) is None
    assert wr.decide(bash("psql < missing.sql", cwd=str(tmp_path)), rs) is None
    assert wr.decide(bash("psql < /dev/stdin", cwd=str(tmp_path)), rs) is None  # not a regular file: skipped


def test_monitor_is_checked_and_other_tools_are_not():
    rs = rules(PUSH)
    assert wr.decide({"tool_name": "Monitor", "tool_input": {"command": "git push origin main"}}, rs)[0] == "ask"
    assert wr.decide({"tool_name": "Read", "tool_input": {"command": "git push origin main"}}, rs) is None
    assert wr.decide({"tool_name": "Bash", "tool_input": {}}, rs) is None


@pytest.mark.parametrize(
    "text, msg",
    [
        ("[[guards.write.rules]]\nmatch = '(unclosed'\n", "rule 1: bad `match` regex"),
        (PUSH + "[[guards.write.rules]]\nmatch = 'x'\nunless = '['\n", "rule 2: bad `unless` regex"),
        ("[[guards.write.rules]]\nmatch = 'x'\ndecision = \"allow\"\n", "`decision` must be"),
        ("[[guards.write.rules]]\nmatch = 'x'\nmathc = 'y'\n", "unknown key(s) mathc"),
        ("[[guards.write.rules]]\nreason = 'no match'\n", "`match` must be a non-empty string"),
        ("[[guards.write.rules]]\nmatch = 'x'\nreason = 3\n", "`reason` must be a string"),
        ("[guards.write]\nrules = 'x'\n", "must be an array of tables"),
        ("[guards.write]\nrules = [1]\n", "rule 1: must be a table"),
    ],
)
def test_bad_rules_are_reported(text, msg):
    with pytest.raises(wr.RuleError, match=re.escape(msg)):
        rules(text)


def test_default_decision_and_reason():
    (r,) = rules("[[guards.write.rules]]\nmatch = 'terraform apply'\n")
    assert r.decision == "ask" and "terraform apply" in r.reason


def uncommented_example_rules() -> str:
    keep = re.compile(r"^# (\[\[guards\.write\.rules\]\]|match = |unless = |decision = |reason = )")
    with open(os.path.join(PLUGIN, "config.example.toml"), encoding="utf-8") as fh:
        return "".join(line[2:] for line in fh if keep.match(line))


@pytest.mark.parametrize(
    "cmd, want",
    [
        ("git push origin main", "ask"),
        ("git push --force origin feature", "ask"),
        ("git push --force-with-lease origin feature", None),
        ("kubectl apply -f deploy.yaml", "ask"),
        ("kubectl --context staging apply -f deploy.yaml", None),
        ("kubectl --context prod-cluster apply -f deploy.yaml", "ask"),
        ("kubectl get pods", None),
        ("terraform plan", None),
        ("terraform apply", "ask"),
        ("psql -h prod-db.example.com -c 'DROP TABLE users'", "deny"),
        ("psql -h localhost -c 'DROP TABLE users'", None),
        ("psql -h prod-db.example.com -c 'select 1'", None),
        ("npm publish", "ask"),
        ("npm publish --dry-run", None),
        ("gh pr merge 12 --squash", "ask"),
        ("gh pr view 12", None),
        ("git status", None),
    ],
)
def test_example_rules(cmd, want):
    text = uncommented_example_rules()
    assert text.count("[[guards.write.rules]]") == 8
    assert rc._MiniToml(text).parse() == rc.parse_toml(text)  # the 3.9 parser reads them too
    got = wr.decide(bash(cmd), rules(text))
    assert (got[0] if got else None) == want


# --- the wrapper, end to end ----------------------------------------------------------------


def run(env, cmd, plugin_dir=PLUGIN, **extra):
    return env.run("write_guard.py", bash(cmd), plugin_dir=plugin_dir, **extra)


def test_off_by_default(env):
    r = run(env, "git push origin main")
    assert r.returncode == 0 and r.stdout == ""
    env.write_config(PUSH)  # rules, but the hook isn't on
    assert run(env, "git push origin main").stdout == ""
    env.write_config("# write-guard = true\n[hooks]\nwrite-guard = false\n" + PUSH)
    assert run(env, "git push origin main").stdout == ""


def test_ask_and_deny(env):
    env.write_config(ON + PUSH + DROP)
    assert decision(run(env, "git push origin main").stdout) == ("ask", "roommates write guard: pushes to the default branch")
    assert decision(run(env, "psql -c 'drop table x'").stdout)[0] == "deny"
    r = run(env, "git log --oneline")
    assert r.returncode == 0 and r.stdout == ""


def test_on_without_rules_allows(env):
    env.write_config(ON)
    assert run(env, "git push origin main").stdout == ""


def test_kill_switch_is_clean(env):
    env.write_config(ON + PUSH)
    for v in ("write-guard", "all", "x,write-guard"):
        r = run(env, "git push origin main", ROOMMATES_DISABLE=v)
        assert r.returncode == 0 and r.stdout == "" and r.stderr == ""


def test_bad_rule_asks(env):
    env.write_config(ON + "[[guards.write.rules]]\nmatch = '(oops'\n")
    d, reason = decision(run(env, "ls").stdout)
    assert d == "ask" and "config problem" in reason and "rule 1" in reason


def test_broken_config_asks_only_if_it_turns_the_guard_on(env):
    env.write_config(ON + "this = = broken\n")
    d, reason = decision(run(env, "ls").stdout)
    assert d == "ask" and "config file has an error" in reason
    env.write_config("[hooks]\nother = true\nthis = = broken\n")
    assert run(env, "ls").stdout == ""


def broken_copy(tmp_path, engine_src=None, budget=None):
    """A copy of the plugin whose rules engine (or wrapper budget) is replaced."""
    dst = tmp_path / "plugin"
    shutil.copytree(PLUGIN, str(dst), ignore=shutil.ignore_patterns("__pycache__"))
    if engine_src is not None:
        (dst / "hooks" / "write_rules.py").write_text(engine_src)
    if budget is not None:
        w = dst / "hooks" / "write_guard.py"
        w.write_text(w.read_text().replace("BUDGET_S = 8", f"BUDGET_S = {budget}"))
    return str(dst)


@pytest.mark.parametrize(
    "src, words",
    [
        ("raise RuntimeError('boom')\n", "RuntimeError: boom"),
        ("def broken(:\n", "SyntaxError"),
        ("import sys\nsys.exit(3)\n", "exit 3"),
        ("print('not json')\n", "an answer it shouldn't"),
        ('import json\nprint(json.dumps({"hookSpecificOutput": {"permissionDecision": "allow"}}))\n', "an answer it shouldn't"),
    ],
)
def test_engine_failures_ask(env, tmp_path, src, words):
    env.write_config(ON + PUSH)
    r = run(env, "ls", plugin_dir=broken_copy(tmp_path, engine_src=src))
    d, reason = decision(r.stdout)
    assert r.returncode == 0 and d == "ask" and words in reason


def test_engine_timeout_asks(env, tmp_path):
    env.write_config(ON + PUSH)
    r = run(env, "ls", plugin_dir=broken_copy(tmp_path, engine_src="import time\ntime.sleep(30)\n", budget=1))
    d, reason = decision(r.stdout)
    assert d == "ask" and "took over 1s" in reason


def test_unreadable_config_asks(env):
    os.makedirs(str(env.config))  # a directory where the file should be: reading it fails
    d, reason = decision(run(env, "ls").stdout)
    assert d == "ask" and "error" in reason


# --- hooks.json wiring -----------------------------------------------------------------------


def hook_commands():
    with open(os.path.join(PLUGIN, "hooks", "hooks.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    out = {}
    for event, groups in cfg["hooks"].items():
        for g in groups:
            for h in g["hooks"]:
                name = re.search(r"hooks/(\w+)\.py", h["command"]).group(1)
                out[name] = (event, g.get("matcher"), h["command"], h["timeout"])
    return out


def test_hooks_json_wiring():
    hooks = hook_commands()
    assert set(hooks) == {"self_match_guard", "write_guard", "agent_model_nudge", "context_nudge"}
    for name, (_event, _matcher, command, timeout) in hooks.items():
        assert os.path.isfile(os.path.join(PLUGIN, "hooks", name + ".py"))
        assert timeout == 10
        if name == "write_guard":
            assert "|| {" in command and command.rstrip().endswith("exit 2; }")
        else:
            assert command.endswith("|| true")
    assert hooks["write_guard"][1] == "Bash|Monitor" and hooks["self_match_guard"][1] == "Bash|Monitor"
    assert hooks["agent_model_nudge"][1] == "Agent|Task"
    assert hooks["context_nudge"][0] == "UserPromptSubmit"


def wired(env, plugin_dir, payload):
    """Run the write guard's hooks.json command line through sh, as Claude Code does."""
    command = hook_commands()["write_guard"][2]
    return subprocess.run(
        ["sh", "-c", command],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env.subprocess_env(CLAUDE_PLUGIN_ROOT=plugin_dir),
        timeout=60,
    )


def test_wiring_blocks_when_the_wrapper_itself_breaks(env, tmp_path):
    env.write_config(ON + PUSH)
    dst = broken_copy(tmp_path)
    with open(os.path.join(dst, "hooks", "write_guard.py"), "w") as fh:
        fh.write("this is not python\n")
    r = wired(env, dst, bash("ls"))
    assert r.returncode == 2 and "blocked to be safe" in r.stderr


def test_wiring_passes_through_normally(env):
    r = wired(env, PLUGIN, bash("ls"))
    assert r.returncode == 0 and r.stdout == ""
    env.write_config(ON + PUSH)
    r = wired(env, PLUGIN, bash("git push origin main"))
    assert r.returncode == 0 and decision(r.stdout)[0] == "ask"
