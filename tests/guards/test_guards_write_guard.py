"""write-guard: opt-in rules (regex -> ask or deny), run by a wrapper that fails closed."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

import pytest
import roommates_common as rc
import write_guard as wg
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


def test_grok_shell_tool_is_checked(env):
    """Grok Build runs this hook on its shell tool, `run_terminal_command`, with Claude's fields."""
    env.write_config(ON + PUSH + DROP)
    grok = bash("psql -c 'drop table x'", tool_name="run_terminal_command", sessionId="s", toolName="run_terminal_command")
    assert decision(run_event(env, grok).stdout)[0] == "deny"
    other = bash("psql -c 'drop table x'", tool_name="run_command")  # Antigravity: not a Bash call
    assert run_event(env, other).stdout == ""


def codex_bash(cmd):
    """A PreToolUse event as Codex sends it: Claude's fields plus `turn_id`."""
    return bash(cmd, session_id="019a3c2e-7b1d-7f00-9c4e-5d2a8b6f1e37", turn_id="t-1", model="m", permission_mode="default")


def test_codex_ask_blocks(env):
    """Codex rejects `ask` and then runs the command, so under Codex an ask rule blocks it and
    tells the model to leave it to the user. Deny rules stay deny."""
    env.write_config(ON + PUSH + DROP)
    d, reason = decision(run_event(env, codex_bash("git push origin main")).stdout)
    assert d == "deny" and reason == "roommates write guard: pushes to the default branch\n" + wg.CODEX_ASK
    assert decision(run_event(env, codex_bash("psql -c 'drop table x'")).stdout) == ("deny", "roommates write guard: drops a table")
    assert run_event(env, codex_bash("git log")).stdout == ""


def test_codex_engine_failure_blocks(env, tmp_path):
    """The wrapper's own fail-closed asks become blocks under Codex too."""
    env.write_config(ON + PUSH)
    r = env.run("write_guard.py", codex_bash("ls"), plugin_dir=broken_copy(tmp_path, engine_src="raise SystemExit(3)\n"))
    d, reason = decision(r.stdout)
    assert d == "deny" and "rules engine failed" in reason and reason.endswith(wg.CODEX_ASK)


def test_codex_ask_text_matches_common():
    assert wg.CODEX_ASK == rc.CODEX_ASK
    assert wg.from_codex(json.dumps(codex_bash("ls"))) and not wg.from_codex(json.dumps(bash("ls")))
    assert not wg.from_codex(json.dumps(codex_bash("ls") | {"sessionId": "s"})) and not wg.from_codex("[1]")


def run_event(env, event):
    return env.run("write_guard.py", event)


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


# --- the sh entry point and hooks.json wiring --------------------------------------------------

ENTRY = 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/write_guard.sh" || exit 2'
SHELLS = [s for s in ("sh", "dash", "bash") if shutil.which(s)]


def hook_commands():
    with open(os.path.join(PLUGIN, "hooks", "hooks.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    out = {}
    for event, groups in cfg["hooks"].items():
        for g in groups:
            for h in g["hooks"]:
                m = re.search(r"hooks/(\w+)\.(py|sh)", h["command"])
                out[m.group(1)] = (event, g.get("matcher"), h["command"], h["timeout"], m.group(1) + "." + m.group(2))
    return out


def test_hooks_json_wiring():
    hooks = hook_commands()
    assert set(hooks) == {"self_match_guard", "write_guard", "agent_model_nudge", "context_nudge"}
    for name, (_event, _matcher, command, timeout, script) in hooks.items():
        assert os.path.isfile(os.path.join(PLUGIN, "hooks", script))
        assert timeout == 10
        if name == "write_guard":
            assert command == ENTRY
        else:
            assert script == name + ".py" and command.endswith("|| true")
    assert hooks["write_guard"][1] == "Bash|Monitor" and hooks["self_match_guard"][1] == "Bash|Monitor"
    assert hooks["agent_model_nudge"][1] == "Agent|Task"
    assert hooks["context_nudge"][0] == "UserPromptSubmit"


def bin_dir(tmp_path, python3=None):
    """A PATH holding only what write_guard.sh needs (no python3 unless given): the shells, tr,
    grep, and optionally a `python3` that is a link to the real one or a failing stub."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    for tool in [*SHELLS, "tr", "grep"]:
        os.symlink(shutil.which(tool), str(d / tool))
    if python3 == "real":
        os.symlink(sys.executable, str(d / "python3"))
    elif python3 == "stub":
        stub = d / "python3"
        stub.write_text("#!/bin/sh\necho 'xcrun: error: invalid active developer path' >&2\nexit 1\n")
        stub.chmod(0o755)
    return str(d)


def wired(env, payload, path=None, plugin_dir=PLUGIN, shell="sh", via_hooks_json=True, **extra):
    """Run the write guard the way Claude Code does: hooks.json's command line through sh (or the
    entry script directly under `shell`), with an optional restricted PATH."""
    if path is not None:
        extra["PATH"] = path
    if via_hooks_json:
        argv = [shutil.which("sh"), "-c", ENTRY]
    else:
        argv = [shutil.which(shell), os.path.join(plugin_dir, "hooks", "write_guard.sh")]
    return subprocess.run(
        argv,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env.subprocess_env(CLAUDE_PLUGIN_ROOT=plugin_dir, **extra),
        timeout=60,
    )


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(
    "config, disable",
    [
        (None, ""),  # no config file at all
        (PUSH, ""),  # rules, but the guard isn't on
        ("[hooks]\nwrite-guard = false\n" + PUSH, ""),
        ("# write-guard = true\n" + PUSH, ""),
        ("[hooks]\nwrite-guard = trueish\n", ""),
        (ON + PUSH, "write-guard"),
        (ON + PUSH, "x, write-guard"),
        (ON + PUSH, " all "),
    ],
)
def test_off_never_needs_python(env, tmp_path, shell, config, disable):
    """Installed but not turned on: no python3 on PATH, and every command still runs."""
    if config is not None:
        env.write_config(config)
    r = wired(env, bash("git push origin main"), path=bin_dir(tmp_path), shell=shell, via_hooks_json=False, ROOMMATES_DISABLE=disable)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("python3", [None, "stub"])
def test_on_without_a_working_python_blocks(env, tmp_path, shell, python3):
    env.write_config(ON + PUSH)
    r = wired(env, bash("ls"), path=bin_dir(tmp_path, python3), shell=shell, via_hooks_json=False)
    assert r.returncode == 2 and "blocked to be safe" in r.stderr and r.stdout == ""


def test_on_without_python_blocks_through_hooks_json(env, tmp_path):
    env.write_config(ON + PUSH)
    r = wired(env, bash("ls"), path=bin_dir(tmp_path))
    assert r.returncode == 2 and "blocked to be safe" in r.stderr


# Every TOML spelling that turns the guard on. The sh pre-check used to miss the inline table
# (and the escaped key), so the hook stayed silent while the doctor said "on".
ENABLING = [
    "[hooks]\nwrite-guard = true\n",
    '[hooks]\n"write-guard" = true\n',
    "[hooks]\n  write-guard=true  # on\n",
    "[hooks]\n'write-guard' = true\n",
    '["hooks"]\nwrite-guard = true\n',
    "hooks.write-guard = true\n",
    '"hooks"."write-guard" = true\n',
    "hooks . 'write-guard' = true\n",
    "hooks = { write-guard = true }\n",
    'hooks = {"write-guard"=true, context-nudge = false}\n',
    'hooks = { context-nudge = false, "write\\u002Dguard" = true }\n',
]
# Lines the loose pre-check lets through to Python, which then decides "off".
LOOSE_BUT_OFF = [
    "hooks = { write-guard = false, context-nudge = true }\n",
    "[hooks]\nwrite-guard = false  # true once I trust it\n",
    "[guards.write]\nnote = 'true'\n",
]


@pytest.mark.parametrize("line", ENABLING)
def test_enabling_line_forms(env, tmp_path, line):
    env.write_config(line)
    r = wired(env, bash("ls"), path=bin_dir(tmp_path))
    assert r.returncode == 2  # seen as on: went on to look for python3
    assert wg.may_be_enabled(line)


@pytest.mark.parametrize("line", ENABLING + LOOSE_BUT_OFF)
def test_hook_and_doctor_agree(env, tmp_path, line):
    """Whatever the spelling, the hook enforces the rules exactly when the doctor says it's on."""
    env.write_config(line + DROP)
    on = rc.hook_enabled("write-guard", rc.parse_toml(line + DROP))
    assert on == (line in ENABLING)
    r = wired(env, bash("psql -c 'drop table x'"), path=bin_dir(tmp_path, "real"))
    assert r.returncode == 0 and r.stderr == ""
    assert (decision(r.stdout) or (None,))[0] == ("deny" if on else None)
    doc = subprocess.run(
        [sys.executable, os.path.join(PLUGIN, "doctor.py")], capture_output=True, text=True, env=env.subprocess_env(), timeout=30
    )
    hook_line = [x for x in doc.stdout.splitlines() if x.startswith("ok hook write-guard")]
    assert hook_line and (": on (config)" if on else ": off (") in hook_line[0], doc.stdout


def test_pre_check_ignores_comments_and_other_values():
    for text in ("# write-guard = true\n", "  # hooks = { write-guard = true }\n", "[hooks]\nwrite-guard = trueish\n", "x = true\n"):
        assert not wg.may_be_enabled(text), text


def test_config_lookup(env, tmp_path):
    path = bin_dir(tmp_path)
    home = env.vars["HOME"]
    with open(os.path.join(home, "rm.toml"), "w") as fh:
        fh.write(ON)
    assert wired(env, bash("ls"), path=path, ROOMMATES_CONFIG="~/rm.toml").returncode == 2  # ~/ expanded
    env.write_config(ON)  # $XDG_CONFIG_HOME/roommates/config.toml
    assert wired(env, bash("ls"), path=path, ROOMMATES_CONFIG="").returncode == 2
    os.makedirs(os.path.join(home, ".config", "roommates"))
    with open(os.path.join(home, ".config", "roommates", "config.toml"), "w") as fh:
        fh.write(ON)
    # a relative XDG_CONFIG_HOME is ignored, as in config_path(): ~/.config is used
    assert wired(env, bash("ls"), path=path, ROOMMATES_CONFIG="", XDG_CONFIG_HOME="rel").returncode == 2
    os.unlink(os.path.join(home, ".config", "roommates", "config.toml"))
    assert wired(env, bash("ls"), path=path, ROOMMATES_CONFIG="", XDG_CONFIG_HOME="rel").returncode == 0


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(
    "cmd, want",
    [("git push origin main", "ask"), ("psql -c 'drop table x'", "deny"), ("git log --oneline", None)],
)
def test_on_with_rules_decides_as_before(env, tmp_path, shell, cmd, want):
    env.write_config(ON + PUSH + DROP)
    r = wired(env, bash(cmd), path=bin_dir(tmp_path, "real"), shell=shell, via_hooks_json=False)
    assert r.returncode == 0 and r.stderr == ""
    assert (decision(r.stdout) or (None,))[0] == want


def test_unreadable_config_goes_on_to_ask(env, tmp_path):
    os.makedirs(str(env.config))  # a directory where the file should be
    r = wired(env, bash("ls"), path=bin_dir(tmp_path, "real"))
    assert r.returncode == 0 and decision(r.stdout)[0] == "ask"


def test_wiring_blocks_when_the_wrapper_itself_breaks(env, tmp_path):
    env.write_config(ON + PUSH)
    dst = broken_copy(tmp_path)
    with open(os.path.join(dst, "hooks", "write_guard.py"), "w") as fh:
        fh.write("this is not python\n")
    r = wired(env, bash("ls"), plugin_dir=dst)
    assert r.returncode == 2 and "blocked to be safe" in r.stderr


def test_wiring_passes_through_normally(env):
    r = wired(env, bash("ls"))
    assert r.returncode == 0 and r.stdout == ""
    env.write_config(ON + PUSH)
    r = wired(env, bash("git push origin main"))
    assert r.returncode == 0 and decision(r.stdout)[0] == "ask"


def test_entry_script_is_shellcheck_clean():
    exe = shutil.which("shellcheck")
    if not exe:
        pytest.skip("shellcheck not installed (CI runs it)")
    r = subprocess.run([exe, "-s", "sh", os.path.join(PLUGIN, "hooks", "write_guard.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
