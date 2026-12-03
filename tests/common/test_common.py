"""Tests for common/roommates_common.py (the copy every plugin vendors)."""

import io
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "common"))
import roommates_common as rc  # noqa: E402

SAMPLE = r"""
# comment
[general]
notify = "none"   # trailing comment
bin_dir = '~/.local/bin'

[browser]
cdp_port = 9_222
action_cursor = true
ratio = 0.25
neg = -3

[guards.context]
first_tokens = 250000

[[guards.write.rules]]
match = '\bgit\s+push\b'
decision = "ask"
reason = "tab\there \"quoted\" é"

[[guards.write.rules]]
match = "terraform apply"
decision = "deny"

[dev]
watch_ports = [
  3000,  # next
  5173,
]
names = ["a", 'b']
inline = { a = 1, b = "two" }
dotted.key = "x"
"""


def test_mini_parser_matches_tomllib():
    mine = rc._MiniToml(SAMPLE).parse()
    assert mine["browser"]["cdp_port"] == 9222
    assert mine["guards"]["write"]["rules"][0]["match"] == r"\bgit\s+push\b"
    assert mine["guards"]["write"]["rules"][0]["reason"] == 'tab\there "quoted" é'
    assert mine["dev"]["watch_ports"] == [3000, 5173]
    assert mine["dev"]["inline"] == {"a": 1, "b": "two"}
    assert mine["dev"]["dotted"] == {"key": "x"}
    tomllib = pytest.importorskip("tomllib")
    assert mine == tomllib.loads(SAMPLE)


@pytest.mark.parametrize(
    "bad",
    ['a = "unterminated', "a = bare", "a = 1\na = 2", 'a = """x"""', "[t\n", "a = [1 2]"],
)
def test_mini_parser_rejects(bad):
    with pytest.raises(rc.TomlError):
        rc._MiniToml(bad).parse()


def test_load_config_missing_file_is_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("ROOMMATES_CONFIG", str(tmp_path / "nope.toml"))
    assert rc.load_config() == {}


def test_get_and_project_config(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".roommates.toml").write_text('[test_pg]\nmigrate = "make migrate"\n')
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    cfg = rc.load_project_config(str(sub))
    assert rc.get(cfg, "test_pg.migrate") == "make migrate"
    assert rc.get(cfg, "test_pg.missing", 7) == 7


def test_project_root_stops_at_the_git_root(tmp_path):
    repo = tmp_path / "repo"
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    (repo / ".git").mkdir()
    assert rc.project_root(str(sub)) is None
    (tmp_path / ".roommates.toml").write_text("")  # above the repo: never applies to it
    assert rc.project_root(str(sub)) is None
    (repo / ".roommates.toml").write_text("")
    assert rc.project_root(str(sub)) == str(repo)
    (sub / ".roommates.toml").write_text("")
    assert rc.project_root(str(sub)) == str(sub)
    outside = tmp_path / "loose" / "dir"
    outside.mkdir(parents=True)
    assert rc.project_root(str(outside)) == str(tmp_path)  # no checkout: any parent counts


def test_project_root_defaults_to_cwd(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".roommates.toml").write_text("")
    monkeypatch.chdir(tmp_path)
    assert rc.project_root() == str(tmp_path)


def test_git_root(tmp_path):
    wt = tmp_path / "wt"
    (wt / "x").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: elsewhere\n")  # a linked worktree has a .git file
    assert rc.git_root(str(wt / "x")) == str(wt)
    assert rc.git_root(str(tmp_path)) is None


def test_contract_home(monkeypatch, tmp_path):
    home = str(tmp_path / "home")
    monkeypatch.setenv("HOME", home)
    assert rc.contract_home(home) == "~"
    assert rc.contract_home(home + "/code/app") == "~/code/app"
    assert rc.contract_home(home + "-other/x") == home + "-other/x"
    assert rc.contract_home("/etc/hosts") == "/etc/hosts"
    assert rc.contract_home("") == ""
    monkeypatch.setenv("HOME", "/")
    assert rc.contract_home("/etc/hosts") == "/etc/hosts"


def test_claude_dirs_honour_claude_config_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert rc.claude_plugins_dir() == os.path.join(str(tmp_path), ".claude", "plugins")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "alt"))
    assert rc.claude_plugins_dir() == os.path.join(str(tmp_path), "alt", "plugins")


def test_xdg_dir_ignores_relative_values(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/path")
    assert rc.xdg_dir("XDG_CACHE_HOME", "~/.cache") == os.path.join(str(tmp_path), ".cache")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
    assert rc.xdg_dir("XDG_CACHE_HOME", "~/.cache") == str(tmp_path / "c")
    assert rc._xdg is rc.xdg_dir  # the old private name still works


def test_parse_toml_subset_is_the_mini_parser():
    assert rc.parse_toml_subset(SAMPLE) == rc._MiniToml(SAMPLE).parse()
    with pytest.raises(rc.TomlError):
        rc.parse_toml_subset('a = """multi"""')


def test_hook_enabled_switches(monkeypatch):
    monkeypatch.delenv("ROOMMATES_DISABLE", raising=False)
    assert rc.hook_enabled("self-match-guard", {})
    assert not rc.hook_enabled("write-guard", {})  # off by default
    assert rc.hook_enabled("write-guard", {"hooks": {"write-guard": True}})
    assert not rc.hook_enabled("self-match-guard", {"hooks": {"self-match-guard": False}})
    monkeypatch.setenv("ROOMMATES_DISABLE", "x, self-match-guard")
    assert not rc.hook_enabled("self-match-guard", {})
    monkeypatch.setenv("ROOMMATES_DISABLE", "all")
    assert not rc.hook_enabled("context-nudge", {})


def test_secrets(tmp_path):
    p = tmp_path / "s.env"
    p.write_text("# c\nexport A='x y'\nB=\"z\"\nbad line\nC=plain\n")
    assert rc.load_secrets(str(p)) == {"A": "x y", "B": "z", "C": "plain"}


def test_scaled_gb():
    assert rc.scaled_gb(2, 0.1, 1.0, 16 * rc.GB) == 2.0
    assert rc.scaled_gb("auto", 0.1, 1.0, 16 * rc.GB) == 1.6
    assert rc.scaled_gb(None, 0.01, 1.0, 16 * rc.GB) == 1.0


def test_memory_reads_something():
    m = rc.memory()
    assert m["total"] > 0 and 0 < m["available"] <= m["total"]


def write_cgroup(root, **files):
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def test_cgroup_memory_v2_v1_and_none(tmp_path):
    v2 = tmp_path / "v2"
    write_cgroup(
        v2, **{"memory.max": "4294967296\n", "memory.current": "3000000000\n", "memory.stat": "anon 1\ninactive_file 1000000000\n"}
    )
    assert rc.cgroup_memory(str(v2)) == {"limit": 4 * rc.GB, "used": 2_000_000_000}
    write_cgroup(v2, **{"memory.swap.max": "0\n", "memory.swap.current": "0\n"})
    assert rc.cgroup_memory(str(v2))["swap_limit"] == 0
    unlimited = tmp_path / "max"
    write_cgroup(unlimited, **{"memory.max": "max\n", "memory.current": "5\n"})
    assert rc.cgroup_memory(str(unlimited)) is None
    v1 = tmp_path / "v1"
    write_cgroup(
        v1,
        **{
            "memory/memory.limit_in_bytes": str(2 * rc.GB),
            "memory/memory.usage_in_bytes": str(rc.GB),
            "memory/memory.stat": "total_inactive_file 1073741824\n",
        },
    )
    assert rc.cgroup_memory(str(v1)) == {"limit": 2 * rc.GB, "used": 0}
    (v1 / "memory" / "memory.limit_in_bytes").write_text(str(2**63 - 4096))
    assert rc.cgroup_memory(str(v1)) is None
    assert rc.cgroup_memory(str(tmp_path / "nothing")) is None


def test_memory_is_capped_by_a_container_limit(tmp_path, monkeypatch):
    """In a container with --memory 4g, /proc/meminfo shows the host's 32 GB: the guard would
    think it had 20 GB free."""
    host = {"MemTotal": 32 * rc.GB, "MemAvailable": 20 * rc.GB, "SwapTotal": 8 * rc.GB, "SwapFree": 8 * rc.GB}
    monkeypatch.setattr(rc, "_meminfo", lambda: dict(host))
    monkeypatch.setattr(rc.sys, "platform", "linux")
    root = tmp_path / "cg"
    write_cgroup(root, **{"memory.max": str(4 * rc.GB), "memory.current": str(3 * rc.GB), "memory.stat": "inactive_file 0\n"})
    monkeypatch.setattr(rc, "CGROUP_ROOT", str(root))
    m = rc.memory()
    assert (m["total"], m["available"], m["cgroup_limit"]) == (4 * rc.GB, rc.GB, 4 * rc.GB)
    assert m["swap_free"] == 8 * rc.GB  # no swap limit set: the host's
    write_cgroup(root, **{"memory.swap.max": str(rc.GB), "memory.swap.current": str(rc.GB // 2)})
    assert rc.memory()["swap_free"] == rc.GB // 2
    write_cgroup(root, **{"memory.max": "max"})
    m = rc.memory()
    assert m["total"] == 32 * rc.GB and "cgroup_limit" not in m


def test_proc_start_and_alive():
    me = os.getpid()
    tok = rc.proc_start(me)
    assert tok and rc.pid_alive(me, tok)
    assert not rc.pid_alive(me, tok + "x")
    assert rc.proc_start(0) is None


def test_leases_sweep_dead_owner(tmp_path):
    leases = rc.Leases("t", root=str(tmp_path))
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    with leases.locked():
        leases.write("dead", {"x": 1}, pid=p.pid, session="s1")
        leases.write("live", {"x": 2}, pid=os.getpid(), session="s2")
        leases.write("manual", {"x": 3}, pid=0, session="")
    seen = []
    dead = leases.sweep(on_dead=lambda d: seen.append(d["key"]))
    assert [d["key"] for d in dead] == ["dead"] and seen == ["dead"]
    assert sorted(d["key"] for d in leases.live()) == ["live", "manual"]
    created = leases.read("live")["created"]
    leases.write("live", {"x": 4})
    assert leases.read("live")["created"] == created and leases.read("live")["x"] == 4
    with pytest.raises(ValueError):
        leases.path("../escape")


def test_session_key(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abcd1234-ffff")
    assert rc.session_key() == "abcd1234"
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert rc.session_key() == "manual"
    assert rc.session_key("../../x") == "x"


def _run_hook_capture(monkeypatch, capsys, fn, stdin="{}", env=None):
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as e:
        rc.run_hook("demo-hook", fn)
    return e.value.code, capsys.readouterr().out


def test_run_hook_fails_open(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("ROOMMATES_CONFIG", str(tmp_path / "none.toml"))

    def boom(event, cfg):
        raise RuntimeError("kaput")

    code, out = _run_hook_capture(monkeypatch, capsys, boom)
    assert code == 0 and out == ""
    assert "kaput" in (tmp_path / "roommates" / "hooks.log").read_text()


def test_run_hook_bad_config_fails_open(monkeypatch, capsys, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("x = = 1\n")
    monkeypatch.setenv("ROOMMATES_CONFIG", str(bad))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    code, out = _run_hook_capture(monkeypatch, capsys, lambda e, c: rc.deny("no"))
    assert code == 0 and out == ""


def test_run_hook_deny_and_kill_switch(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("ROOMMATES_CONFIG", str(tmp_path / "none.toml"))
    code, out = _run_hook_capture(monkeypatch, capsys, lambda e, c: rc.deny("because " + e["tool_name"]), '{"tool_name": "Bash"}')
    assert code == 0
    assert json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] == "because Bash"
    code, out = _run_hook_capture(monkeypatch, capsys, lambda e, c: rc.deny("x"), env={"ROOMMATES_DISABLE": "demo-hook"})
    assert out == ""


def test_rewrite_keeps_other_fields(capsys):
    rc.rewrite({"command": "a", "timeout": 5}, {"command": "b"}, "why", "told")
    o = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert o["updatedInput"] == {"command": "b", "timeout": 5} and o["additionalContext"] == "told"


def test_notify_none(monkeypatch):
    assert rc.notify("t", "b", {"general": {"notify": "none"}}) == "none"


HOSTILE = "Jake\u2019s app \u2018x\u2019 'y' $(Write-Output pwned) `whoami` \"q\" \u201cz\u201d\nline 2"


def test_wsl_toast_passes_text_as_data_not_code(monkeypatch):
    """Title and body reach PowerShell only through the environment, never inside the script, so
    curly quotes (PowerShell ends strings on them too), $(...), backticks and newlines can't break
    or inject into it. WSLENV must list the variables or WSL won't pass them to Windows."""
    calls = []
    monkeypatch.setattr(rc.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))
    monkeypatch.setenv("WSLENV", "USERPROFILE/p")
    assert rc.notify("title " + HOSTILE, HOSTILE, {"general": {"notify": "wsl-toast"}}) == "wsl-toast"
    ((argv, kw),) = calls
    assert argv[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    script = argv[4]
    for piece in ("\u2019", "pwned", "`whoami`", "line 2", "Jake"):
        assert piece not in script
    assert "$env:RM_TITLE" in script and "$env:RM_BODY" in script
    env = kw["env"]
    assert env["RM_TITLE"] == "title " + HOSTILE and env["RM_BODY"] == HOSTILE
    assert env["WSLENV"].split(":") == ["USERPROFILE/p", "RM_TITLE/u", "RM_BODY/u"]


def test_wsl_toast_command_does_not_repeat_wslenv_entries(monkeypatch):
    monkeypatch.setenv("WSLENV", "RM_TITLE/u:RM_BODY/u")
    _, env = rc.wsl_toast_command("t", "b")
    assert env["WSLENV"] == "RM_TITLE/u:RM_BODY/u"
    monkeypatch.delenv("WSLENV")
    assert rc.wsl_toast_command("t", "b")[1]["WSLENV"] == "RM_TITLE/u:RM_BODY/u"


def test_vendored_copies_match():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "sync-common"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_rewrite_has_no_decision_by_default(capsys):
    rc.rewrite({"command": "a"}, {"command": "b"}, "why")
    o = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert "permissionDecision" not in o and o["updatedInput"] == {"command": "b"}
    rc.rewrite({"command": "a"}, {"command": "b"}, "why", decision="allow")
    o = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert o["permissionDecision"] == "allow" and o["permissionDecisionReason"] == "why"


def test_claude_session_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "sessions").mkdir()
    me = os.getpid()
    tok = rc.proc_start(me)
    (tmp_path / "sessions" / f"{me}.json").write_text(json.dumps({"pid": me, "procStart": tok, "sessionId": "s1"}))
    (tmp_path / "sessions" / "notes.json").write_text("{}")
    assert rc.claude_config_dir() == str(tmp_path)
    assert rc.claude_session_entry(me)["sessionId"] == "s1"
    assert [e["sessionId"] for e in rc.claude_sessions()] == ["s1"]
    if sys.platform.startswith("linux"):  # a reused pid: same number, other start time
        (tmp_path / "sessions" / f"{me}.json").write_text(json.dumps({"pid": me, "procStart": "1", "sessionId": "s1"}))
        assert rc.claude_session_entry(me) is None
        assert rc.claude_sessions() == [] and len(rc.claude_sessions(live_only=False)) == 1


def test_session_pid_finds_registered_ancestor(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "sessions").mkdir()
    parent = os.getppid()
    (tmp_path / "sessions" / f"{parent}.json").write_text(json.dumps({"pid": parent, "procStart": rc.proc_start(parent)}))
    assert rc.session_pid() == parent


def test_lazy_modules_import_on_use():
    code = (
        "import sys; sys.path.insert(0, %r); import roommates_common as rc;"
        " print('subprocess' in sys.modules); rc.which('sh'); print('shutil' in sys.modules)"
    )
    r = subprocess.run([sys.executable, "-c", code % os.path.join(ROOT, "common")], capture_output=True, text=True)
    assert r.stdout.split() == ["False", "True"], r.stderr


def test_is_wsl_needs_interop_and_never_counts_containers(tmp_path, monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    (tmp_path / "proc" / "sys" / "fs" / "binfmt_misc").mkdir(parents=True)
    (tmp_path / "proc" / "version").write_text("Linux version 6.6.0-microsoft-standard-WSL2\n")
    assert not rc.is_wsl(str(tmp_path))  # a WSL kernel alone: e.g. a container on WSL2
    (tmp_path / "proc" / "sys" / "fs" / "binfmt_misc" / "WSLInterop").write_text("enabled\n")
    assert rc.is_wsl(str(tmp_path))
    (tmp_path / ".dockerenv").write_text("")
    assert not rc.is_wsl(str(tmp_path))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    assert not rc.is_wsl(str(tmp_path))  # a container never counts
    (tmp_path / ".dockerenv").unlink()
    assert rc.is_wsl(str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    assert not rc.is_wsl(str(tmp_path))


# --- session identity across harnesses -------------------------------------------------------

CODEX_ID = "019a3c2e-7b1d-7f00-9c4e-5d2a8b6f1e37"  # a UUIDv7, the shape of Codex's ids


@pytest.fixture
def no_harness_env(monkeypatch):
    for _, var in rc.SESSION_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("CLAUDE_PID", raising=False)


def fake_tree(monkeypatch, tree):
    """Pretend this process's ancestors are `tree`: [(pid, argv), ...], nearest first."""
    monkeypatch.setattr(rc, "_ancestors", lambda limit=16: [p for p, _ in tree])
    monkeypatch.setattr(rc, "_cmdline", lambda pid: dict(tree).get(pid, []))


@pytest.mark.parametrize(
    "argv, want",
    [
        (["claude", "--resume"], "claude"),
        (["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"], "claude"),
        (["/home/u/.local/share/claude-code/bin/x"], "claude"),
        (["node", "/usr/lib/node_modules/@openai/codex/bin/codex.js"], "codex"),
        (["/usr/lib/node_modules/@openai/codex/vendor/x86_64-unknown-linux-musl/codex/codex", "resume"], "codex"),
        (["/opt/codex-x86_64-unknown-linux-musl", "app-server"], "codex"),
        (["/home/u/.local/bin/grok"], "grok"),
        (["/home/u/.local/bin/agy", "-p", "hi"], "antigravity"),
        (["/home/u/.antigravity-server/bin/abc/node", "server.js"], "antigravity"),
        (["bash", "-c", "echo codex grok agy"], ""),
        (["python3", "train.py", "--out", "/x/antigravity/y"], ""),
        ([], ""),
    ],
)
def test_process_harness(monkeypatch, argv, want):
    monkeypatch.setattr(rc, "_cmdline", lambda pid: argv)
    assert rc.process_harness(123) == want


def test_session_id_claude_only_is_unchanged(no_harness_env, monkeypatch):
    def boom(limit=16):
        raise AssertionError("no process walk when only Claude Code's id is set")

    monkeypatch.setattr(rc, "_ancestors", boom)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abcd1234-ffff")
    assert (rc.session_id(), rc.harness(), rc.session_key()) == ("abcd1234-ffff", "claude", "abcd1234")


def test_session_id_codex(no_harness_env, monkeypatch):
    monkeypatch.setenv("CODEX_SESSION_ID", CODEX_ID)
    assert (rc.session_id(), rc.harness()) == (CODEX_ID, "codex")


def test_nested_harness_nearest_ancestor_wins(no_harness_env, monkeypatch):
    # Codex started from a Claude Code Bash tool: its shells inherit CLAUDE_CODE_SESSION_ID too.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "c1aude00-0000")
    monkeypatch.setenv("CODEX_SESSION_ID", CODEX_ID)
    fake_tree(monkeypatch, [(30, ["bash"]), (20, ["codex"]), (10, ["claude"])])
    assert (rc.harness(), rc.session_id(), rc.session_pid()) == ("codex", CODEX_ID, 20)
    # ...and the reverse: Claude Code started inside Codex.
    fake_tree(monkeypatch, [(30, ["bash"]), (20, ["claude"]), (10, ["codex"])])
    assert (rc.harness(), rc.session_id()) == ("claude", "c1aude00-0000")
    # No harness process found: Claude Code first, as before.
    fake_tree(monkeypatch, [(30, ["bash"])])
    assert rc.session_id() == "c1aude00-0000"


def test_harness_without_env_comes_from_ancestors(no_harness_env, monkeypatch):
    fake_tree(monkeypatch, [(30, ["bash"]), (20, ["/home/u/.local/bin/agy"]), (10, ["systemd"])])
    assert (rc.harness(), rc.session_id(), rc.session_key(), rc.session_pid()) == ("antigravity", "", "manual", 20)
    fake_tree(monkeypatch, [(30, ["bash"]), (10, ["tmux"])])
    assert (rc.harness(), rc.session_pid()) == ("", 0)


def test_session_key_uses_random_tail_of_time_ordered_ids():
    # Two Codex sessions started 30 s apart share their first 8 characters.
    a, b = "019a3c2e-7b1d-7f00-9c4e-5d2a8b6f1e37", "019a3c2e-f3a0-7c11-8d02-aa41c07b9e12"
    assert a[:8] == b[:8] and rc.session_key(a) != rc.session_key(b)
    assert rc.session_key(a) == "8b6f1e37"
    # Claude Code's random (v4) ids keep their first 8 characters.
    assert rc.session_key("3f2b8c1d-4e5f-4a6b-9c7d-0e1f2a3b4c5d") == "3f2b8c1d"


def test_event_session_id():
    assert rc.event_session_id({"session_id": "s", "sessionId": "t"}) == "s"
    assert rc.event_session_id({"sessionId": "t"}) == "t"
    assert rc.event_session_id({"conversationId": "u"}) == "u"
    assert rc.event_session_id({"session_id": None}) == ""
    assert rc.event_session_id({}) == ""


def test_session_alive(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    me = os.getpid()
    assert rc.session_alive(me) and rc.session_alive(me, rc.proc_start(me))
    assert not rc.session_alive(0) and not rc.session_alive(me, "not-my-start")
    if sys.platform.startswith("linux"):  # a Claude Code record for another process under this pid
        (tmp_path / "sessions").mkdir()
        (tmp_path / "sessions" / f"{me}.json").write_text(json.dumps({"pid": me, "procStart": "1"}))
        assert not rc.session_alive(me)
        assert rc.session_alive(me, rc.proc_start(me))  # the start token is proof enough


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_current_session_under_a_process_named_codex(tmp_path):
    """End to end on real processes: a shell whose executable is called `codex` runs Python,
    which finds that shell as its session owner."""
    fake = tmp_path / "codex"
    fake.symlink_to("/bin/sh")
    probe = "import sys, json; sys.path.insert(0, %r); import roommates_common as rc; print(json.dumps(rc.current_session()))"
    probe %= os.path.join(ROOT, "common")
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID")}
    env["CODEX_SESSION_ID"] = CODEX_ID
    r = subprocess.run([str(fake), "-c", f'{sys.executable} -c "{probe}"; echo "$$"'], capture_output=True, text=True, env=env)
    got, shell_pid = r.stdout.splitlines()
    got = json.loads(got)
    assert got["harness"] == "codex" and got["id"] == CODEX_ID and got["key"] == "8b6f1e37"
    assert got["pid"] == int(shell_pid) and got["start"]


def test_read_event_renames_other_harness_shell_tools():
    grok = rc.read_event(io.StringIO(json.dumps({"tool_name": "run_terminal_command", "tool_input": {"command": "ls"}})))
    assert grok["tool_name"] == "Bash" and grok["tool_input"] == {"command": "ls"}
    for name in ("Bash", "Monitor", "run_command", "Read"):
        assert rc.read_event(io.StringIO(json.dumps({"tool_name": name})))["tool_name"] == name
    assert rc.read_event(io.StringIO("[1]")) == {} and rc.read_event(io.StringIO("nope")) == {}


# A PreToolUse event as Codex sends it (codex-rs/hooks/schema/generated/pre-tool-use.command.input.schema.json).
CODEX_EVENT = {
    "session_id": CODEX_ID,
    "turn_id": "t-1",
    "transcript_path": None,
    "cwd": "/tmp",
    "hook_event_name": "PreToolUse",
    "model": "gpt-x",
    "permission_mode": "default",
    "tool_name": "Bash",
    "tool_use_id": "call-1",
    "tool_input": {"command": "npx jest"},
}


def test_event_harness():
    assert rc.event_harness(CODEX_EVENT) == "codex"
    assert rc.event_harness({"session_id": "s", "tool_name": "Bash", "tool_input": {}}) == "claude"
    assert rc.event_harness({"session_id": "s", "sessionId": "s", "tool_name": "run_terminal_command"}) == "grok"
    assert rc.event_harness(dict(CODEX_EVENT, sessionId="s")) == "grok"  # Grok's camelCase copies win
    assert rc.event_harness({"conversationId": "c", "toolCall": {}}) == "antigravity"
    assert rc.event_harness({}) == "claude"


def _pre(**spec):
    return {"hookSpecificOutput": dict({"hookEventName": "PreToolUse"}, **spec)}


def test_for_harness_codex_ask_blocks():
    out = rc.for_harness(_pre(permissionDecision="ask", permissionDecisionReason="pushes to main"), "codex")
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    assert spec["permissionDecisionReason"] == "pushes to main\n" + rc.CODEX_ASK
    assert rc.for_harness(_pre(permissionDecision="ask"), "codex")["hookSpecificOutput"]["permissionDecisionReason"] == rc.CODEX_ASK


def test_for_harness_codex_rewrite_gets_allow():
    out = rc.for_harness({"systemMessage": "m", **_pre(updatedInput={"command": "x"}, additionalContext="c")}, "codex")
    assert out == {"systemMessage": "m", **_pre(updatedInput={"command": "x"}, additionalContext="c", permissionDecision="allow")}


@pytest.mark.parametrize(
    "out",
    [
        _pre(permissionDecision="deny", permissionDecisionReason="r"),
        _pre(additionalContext="c"),
        _pre(updatedInput={"command": "x"}, permissionDecision="deny", permissionDecisionReason="r"),
        {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "c"}},
        {},
    ],
)
def test_for_harness_codex_leaves_accepted_forms(out):
    assert rc.for_harness(out, "codex") == out


@pytest.mark.parametrize("h", ["claude", "grok", "antigravity", ""])
def test_for_harness_others_unchanged(h):
    for out in (_pre(permissionDecision="ask", permissionDecisionReason="r"), _pre(updatedInput={"command": "x"})):
        assert rc.for_harness(out, h) == out


def test_output_helpers_follow_the_event(monkeypatch, capsys):
    """ask() and rewrite() write Codex's form only after reading a Codex event."""
    monkeypatch.setattr(rc, "_event_harness", "claude")
    rc.ask("r")
    rc.rewrite({"command": "a"}, {"command": "b"}, "why")
    claude = [json.loads(line)["hookSpecificOutput"] for line in capsys.readouterr().out.splitlines()]
    assert claude[0]["permissionDecision"] == "ask" and "permissionDecision" not in claude[1]
    rc.read_event(io.StringIO(json.dumps(CODEX_EVENT)))
    rc.ask("r")
    rc.rewrite({"command": "a"}, {"command": "b"}, "why")
    codex = [json.loads(line)["hookSpecificOutput"] for line in capsys.readouterr().out.splitlines()]
    assert codex[0]["permissionDecision"] == "deny" and codex[1]["permissionDecision"] == "allow"
    assert codex[1]["updatedInput"] == {"command": "b"}
