"""self-match-guard: deny pgrep -f / pkill -f patterns that match their own shell."""

from __future__ import annotations

import shutil
import subprocess
import sys
import uuid

import pytest
import self_match_guard as g
import shell_lex as sl
from guards_helpers import decision

DENY = [
    "until ! pgrep -f job.py >/dev/null; do sleep 3; done; tail -5 out.log",
    'until ! pgrep -f "replay.py --fast" >/dev/null; do sleep 5; done',
    'until ! pgrep -f "replay.py|job.py" >/dev/null; do sleep 3; done',
    "while pgrep -af 'app.workers.export' >/dev/null; do sleep 10; done",
    "pgrep -fa replay | cut -c1-120",
    "pgrep -f job.py && echo running",
    "pgrep --full replay",
    "pgrep -l -f job.py",
    "pgrep -u app -f job.py",
    "pgrep -u1000 -f job.py",
    "pgrep -if JOB.PY",
    "pgrep -f -- job.py",
    "pkill -f run_eval.py; echo killed",
    "pkill -9 -f worker.py",
    "pkill -TERM -f worker.py",
    "pkill --signal TERM -f worker.py",
    "sudo -u app pkill -f worker.py",
    "timeout 30 pgrep -f worker.py",
    "nice -n 10 pgrep -f worker.py",
    "env A=1 pgrep -f worker.py",
    "FOO=1 pgrep -f worker.py",
    "! pgrep -f worker.py",
    "if pgrep -f worker.py; then echo up; fi",
    "x=$(pgrep -f worker.py); echo $x",
    'echo "pids: $(pgrep -f worker.py)"',
    "echo `pgrep -f worker.py`",
    "(cd /tmp && pgrep -f worker.py)",
    "{ pgrep -f worker.py; }",
    "ls && pgrep -f worker.py || true",
    "timeout 60 bash -c \"until ! pgrep -f 'python /tmp/x/.*/dump.py' >/dev/null; do sleep 5; done\"",
    "bash -lc 'pgrep -f worker.py'",
    'sh -c "pgrep -f worker.py"',
    "watch -n 2 'pgrep -f worker.py'",
    "eval 'pgrep -f worker.py'",
    "bash <<'EOF'\npgrep -f worker.py\nEOF",
    "(python3 job.py &) ; until ! pgrep -f '[j]ob.py'; do sleep 3; done",  # bare name elsewhere
    "pkill -f '^python3 -c busy$' ; sleep 0.5; pgrep -af \"busy loop\" || echo none; echo busy loop",
    "pgrep -f '\\<worker\\>'",
    "ls\npgrep -f worker.py",
    "ls \\\n && pgrep -f worker.py",
]

ALLOW = [
    "until ! pgrep -f '[j]ob.py' >/dev/null; do sleep 3; done",
    "pgrep -f '[r]eplay.py --fast'",
    'pgrep -f "[w]orker.py"',
    "pgrep -f '[r]eplay.py|[j]ob.py'",
    "pgrep replay",  # without -f only process names are matched
    "pkill worker",
    "pgrep -x -f 'python3 job.py'",
    "pgrep -vf job.py",
    "P=$(cat job.pid); while kill -0 $P 2>/dev/null; do sleep 3; done",
    'pgrep -f "$PATTERN"',
    'pgrep -f "${NAME}.py"',
    'pgrep -f "$(cat name.txt)"',
    "ps aux | grep replay | grep -v grep",
    "python3 job.py & wait $!",
    "grep -n pgrep hooks/*.py",
    "grep -rn 'pgrep -f job.py' .",
    'echo "pgrep -f job.py is a trap"',
    "git commit -q -F - <<'EOF'\nguard: deny pgrep -f patterns that match their shell\nEOF\ngit log -1",
    "cat > note.md <<EOF\nuntil ! pgrep -f job.py; do sleep 3; done\nEOF",
    "# pgrep -f job.py\nls",
    "ls # pgrep -f job.py",
    "pgrep -f",
    "pgrep -F job.pid -f",
    "killall job.py",
    "pgrep -f '^python3 job.py$'",
    "pgrep -f 'job\\.py'",  # the shell's text holds `job\.py`, which the regex doesn't match
    "pgrep -f 'worker[[:digit:]]*.py'",
    "",
]


# BSD pgrep/pkill (macOS) leave out their own ancestors unless -a is given, so of the DENY cases
# only these still match their shell there.
DENY_ON_MACOS = [
    "while pgrep -af 'app.workers.export' >/dev/null; do sleep 10; done",
    "pgrep -fa replay | cut -c1-120",
    "pkill -f '^python3 -c busy$' ; sleep 0.5; pgrep -af \"busy loop\" || echo none; echo busy loop",
    "until ! pgrep -a -f job.py; do sleep 1; done",
    "pkill -af worker.py",
]
PLATFORMS = ["linux", "darwin"]


def test_macos_cases_are_deny_cases():
    assert set(DENY_ON_MACOS[:3]) <= set(DENY)


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("cmd", DENY + DENY_ON_MACOS[3:])
def test_denies(cmd, platform):
    want = platform == "linux" or cmd in DENY_ON_MACOS
    assert bool(g.self_matches(cmd, platform)) == want, cmd
    reason = g.decide({"tool_name": "Bash", "tool_input": {"command": cmd}}, {}, platform)
    if want:
        assert reason and "matches this command's own text" in reason
        assert ("dropping `-a`" in reason) == (platform == "darwin")
    else:
        assert reason is None


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("cmd", ALLOW)
def test_allows(cmd, platform):
    assert not g.self_matches(cmd, platform), cmd
    assert g.decide({"tool_name": "Bash", "tool_input": {"command": cmd}}, {}, platform) is None


@pytest.mark.parametrize(
    "cmd", ["pgrep -f 'unclosed", 'pgrep -f "x', "echo $(pgrep -f a", "echo `pgrep", "cat <<EOF\nno end", "a | | b ;;"]
)
def test_odd_input_never_raises(cmd):
    g.decide({"tool_name": "Bash", "tool_input": {"command": cmd}}, {})


def test_monitor_tool_is_checked_and_others_are_not():
    cmd = "until ! pgrep -f job.py; do sleep 1; done; echo done"
    assert g.decide({"tool_name": "Monitor", "tool_input": {"command": cmd, "description": "x"}}, {}, "linux")
    assert g.decide({"tool_name": "Read", "tool_input": {"command": cmd}}, {}) is None
    assert g.decide({"tool_name": "Bash", "tool_input": {"command": 42}}, {}) is None
    assert g.decide({"tool_name": "Bash"}, {}) is None


@pytest.mark.parametrize(
    "cmd, fixed",
    [
        ("until ! pgrep -f job.py >/dev/null; do sleep 3; done", "until ! pgrep -f '[j]ob.py' >/dev/null; do sleep 3; done"),
        ('pgrep -f "replay.py|job.py"', "pgrep -f '[r]eplay.py|[j]ob.py'"),
        ("pkill -9 -f worker.py", "pkill -9 -f '[w]orker.py'"),
        ("watch -n 2 'pgrep -f worker.py'", "watch -n 2 'pgrep -f \"[w]orker.py\"'"),
        (
            "timeout 60 bash -c \"until ! pgrep -f 'python dump.py'; do sleep 5; done\"",
            "timeout 60 bash -c \"until ! pgrep -f '[p]ython dump.py'; do sleep 5; done\"",
        ),
        ("x=$(pgrep -f worker.py); echo $x", "x=$(pgrep -f '[w]orker.py'); echo $x"),
    ],
)
def test_reason_gives_fixed_command(cmd, fixed):
    reason = g.decide({"tool_name": "Bash", "tool_input": {"command": cmd}}, {}, "linux")
    assert "\n" + fixed + "\n" in reason
    assert not g.self_matches(fixed, "linux")


def test_reason_when_bare_name_is_elsewhere():
    cmd = "python3 job.py & until ! pgrep -f '[j]ob.py'; do sleep 3; done"
    reason = g.decide({"tool_name": "Bash", "tool_input": {"command": cmd}}, {}, "linux")
    assert "bare name also appears elsewhere" in reason
    cmd = "python3 job.py & until ! pgrep -f job.py; do sleep 3; done"
    reason = g.decide({"tool_name": "Bash", "tool_input": {"command": cmd}}, {}, "linux")
    assert "bare name also appears elsewhere" in reason


@pytest.mark.parametrize(
    "pat, out",
    [
        ("job.py", "[j]ob.py"),
        ("^python3 job", "^[p]ython3 job"),
        ("a.py|b.py", "[a].py|[b].py"),
        ("(foo|bar)\\.py", "([f]oo|[b]ar)\\.py"),
        ("\\.py", "\\.[p]y"),
        ("[j]ob", None),
        ("...", None),
        ("a|", None),
    ],
)
def test_bracket(pat, out):
    assert g.bracket(pat) == out


@pytest.mark.parametrize(
    "args, pattern, flags",
    [
        ("-f job", "job", "f"),
        ("-af job", "job", "af"),
        ("-u app -f job", "job", "f"),
        ("-u1000 -f job", "job", "f"),
        ("--full job", "job", "f"),
        ("--signal TERM --full job", "job", "f"),
        ("--signal=TERM -f job", "job", "f"),
        ("-f -- -job", "-job", "f"),
        ("-f", None, "f"),
    ],
)
def test_parse_call(args, pattern, flags):
    words = sl.commands("pkill " + args)[0].words[1:]
    pat, got = g.parse_call("pkill", words)
    assert (pat.text if pat else None) == pattern
    assert got == flags


def test_hook_denies_through_stdin(env):
    # -a: denied on every platform (on macOS it brings the calling shell back into the match)
    r = env.run("self_match_guard.py", {"tool_name": "Bash", "tool_input": {"command": "pgrep -af job.py; echo"}})
    assert r.returncode == 0
    assert decision(r.stdout)[0] == "deny"


@pytest.mark.parametrize(
    "stdin", ["", "not json", "[1, 2]", '{"tool_name": "Bash", "tool_input": "x"}', '{"tool_input": {"command": null}}']
)
def test_fails_open_on_garbage(env, stdin):
    r = env.run("self_match_guard.py", stdin)
    assert r.returncode == 0 and r.stdout == ""


def test_fails_open_on_bad_config(env):
    env.write_config("this is = = not toml\n")
    r = env.run("self_match_guard.py", {"tool_name": "Bash", "tool_input": {"command": "pkill -f job.py"}})
    assert r.returncode == 0 and r.stdout == ""


def test_kill_switches(env):
    event = {"tool_name": "Bash", "tool_input": {"command": "pgrep -af job.py; echo"}}
    assert env.run("self_match_guard.py", event).stdout != ""  # denied with no switch set
    assert env.run("self_match_guard.py", event, ROOMMATES_DISABLE="self-match-guard").stdout == ""
    assert env.run("self_match_guard.py", event, ROOMMATES_DISABLE="all").stdout == ""
    env.write_config("[hooks]\nself-match-guard = false\n")
    assert env.run("self_match_guard.py", event).stdout == ""


@pytest.mark.skipif(not shutil.which("pgrep"), reason="pgrep not installed")
@pytest.mark.skipif(sys.platform != "darwin" and not sys.platform.startswith("linux"), reason="Linux or macOS only")
def test_the_trap_is_real_and_the_guard_agrees():
    """The gotcha itself, on this machine, and the guard's verdict on the same commands. Only pgrep
    (read-only) is run. procps pgrep (Linux, WSL) finds its own calling shell; BSD pgrep (macOS)
    leaves its ancestors out unless -a is given. The pgrep call is not the shell's last command, as
    in a real wait loop: some shells (macOS bash) exec a lone last command in place of the shell,
    which would leave no shell to find."""
    name = "rm-probe-" + uuid.uuid4().hex[:12]
    bracketed = f"'[{name[0]}]{name[1:]}'"
    found = {}
    for label, args in (("plain", f"-f {name}"), ("with -a", f"-a -f {name}"), ("bracketed", f"-f {bracketed}")):
        cmd = f"pgrep {args} >/dev/null; rc=$?; exit $rc"
        found[label] = subprocess.run(["bash", "-c", cmd], check=False).returncode == 0
        assert bool(g.self_matches(cmd)) == found[label], (label, cmd)
    assert found == {"plain": sys.platform != "darwin", "with -a": True, "bracketed": False}


def test_grok_shell_tool_end_to_end(env):
    """Through the hook script, as Grok Build calls it: its shell tool is `run_terminal_command`."""
    ev = {"tool_name": "run_terminal_command", "tool_input": {"command": "pgrep -af job.py", "description": "x"}}
    got = decision(env.run("self_match_guard.py", ev).stdout)  # -a: denied on macOS too
    assert got and got[0] == "deny"
