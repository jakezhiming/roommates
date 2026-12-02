"""session-digest against synthetic transcripts under a fake CLAUDE_CONFIG_DIR."""

import datetime as dt
import importlib.util
import os
import sys

import pytest

# pytest runs in importlib mode, so conftest isn't importable by name: load its helpers directly.
_spec = importlib.util.spec_from_file_location("sessions_helpers_digest", os.path.join(os.path.dirname(__file__), "conftest.py"))
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)
assistant, dead_pid, git, load_cli, run_cli = h.assistant, h.dead_pid, h.git, h.load_cli, h.run_cli
tool_result, tool_use, usage, user = h.tool_result, h.tool_use, h.usage, h.user
write_config, write_registry, write_transcript = h.write_config, h.write_registry, h.write_transcript

sd = load_cli("session-digest")

NOW = dt.datetime.now(dt.timezone.utc)
SID_A = "aaaa1111-0000-4000-8000-000000000001"
SID_B = "bbbb2222-0000-4000-8000-000000000002"
SID_C = "cccc3333-0000-4000-8000-000000000003"


def ago(minutes):
    return NOW - dt.timedelta(minutes=minutes)


def checkout_session(cwd="/work/demo-app"):
    """A session with a compaction, a sidechain, tool output, edits and a PR."""
    return [
        {"type": "custom-title", "customTitle": "demo: checkout flow", "sessionId": SID_A},
        user("BEFORE-COMPACTION question", ago(120), cwd=cwd),
        assistant("BEFORE-COMPACTION answer", ago(119), cwd=cwd),
        {"type": "system", "subtype": "compact_boundary", "timestamp": "x"},
        user("Summary: we are fixing the cart total rounding.", ago(60), cwd=cwd, isCompactSummary=True),
        user("<system-reminder>REMINDER-TEXT</system-reminder>Please fix the rounding in the cart total.", ago(50), cwd=cwd),
        user("<command-name>/clear</command-name>", ago(50), cwd=cwd),
        user("META-CAVEAT", ago(50), cwd=cwd, isMeta=True),
        assistant(
            [
                {"type": "thinking", "thinking": "THINKING-TEXT"},
                tool_use("Bash", command="pytest -q tests/test_cart.py", description="Run the cart tests"),
            ],
            ago(49),
            cwd=cwd,
            usage=usage("1h"),
        ),
        tool_result("SECRET-TOOL-OUTPUT 3 failed", ago(48), cwd=cwd),
        assistant([tool_use("Edit", file_path=cwd + "/src/cart.py", old_string="a", new_string="b")], ago(47), cwd=cwd),
        assistant("SIDECHAIN-REPLY", ago(46), cwd=cwd, isSidechain=True),
        user("SIDECHAIN-PROMPT", ago(46), cwd=cwd, isSidechain=True),
        assistant("Fixed it; opened https://github.com/example/demo-app/pull/42 for review.", ago(45), cwd=cwd, usage=usage("1h")),
        {"type": "pr-link", "prUrl": "https://github.com/example/demo-app/pull/41", "sessionId": SID_A},
        {"type": "some-future-record", "payload": {"x": 1}},
    ]


def test_digest_keeps_what_matters_and_drops_the_rest(tmp_path):
    write_transcript(SID_A, checkout_session(), extra_lines=["not json at all", "[1, 2]", ""])
    r = run_cli("session-digest", "aaaa1111")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert out.startswith("# Session digest: demo: checkout flow")
    assert "Summary: we are fixing the cart total rounding." in out
    assert "## Turns since the last compaction" in out
    assert "> Please fix the rounding in the cart total." in out
    assert "Commands run: Run the cart tests" in out
    assert "/work/demo-app/src/cart.py (1)" in out
    assert "https://github.com/example/demo-app/pull/41" in out and "https://github.com/example/demo-app/pull/42" in out
    assert "Assistant, last reply:\n> Fixed it" in out
    for gone in ("BEFORE-COMPACTION", "SECRET-TOOL-OUTPUT", "SIDECHAIN", "REMINDER-TEXT", "THINKING-TEXT", "META-CAVEAT", "/clear"):
        assert gone not in out, gone


def test_budget_drops_oldest_turns_first():
    recs = [{"type": "custom-title", "customTitle": "demo: long session"}]
    for i in range(40):
        recs.append(user(f"question {i:02d} " + "x" * 400, ago(200 - i * 4)))
        recs.append(assistant(f"answer {i:02d} " + "y" * 900, ago(199 - i * 4), usage=usage()))
    write_transcript(SID_A, recs)
    r = run_cli("session-digest", "long session", "--max-chars", "4000")
    assert r.returncode == 0, r.stderr
    assert len(r.stdout) <= 4200
    assert "older turns dropped to fit 4000 chars" in r.stdout
    assert "question 39" in r.stdout and "answer 39" in r.stdout
    assert "question 00" not in r.stdout


def test_budget_from_config_and_bad_value():
    write_transcript(SID_A, checkout_session())
    write_config("[sessions]\ndigest_max_chars = 10\n")
    r = run_cli("session-digest", "aaaa")
    assert r.returncode == 1 and "digest_max_chars" in r.stderr


def test_long_reply_keeps_its_end():
    tail = "NOT DONE: the refund path still rounds twice."
    write_transcript(SID_A, [user("go", ago(10)), assistant("start " + "z" * 20000 + " " + tail, ago(9), usage=usage())])
    r = run_cli("session-digest", "aaaa1111", "--max-chars", "6000")
    assert tail in r.stdout and "chars cut" in r.stdout


def test_listing_newest_first_and_skips_self():
    write_transcript(
        SID_A, [{"type": "custom-title", "customTitle": "demo: older"}, user("hi", ago(300)), assistant("ok", ago(299), usage=usage())]
    )
    write_transcript(
        SID_B, [{"type": "custom-title", "customTitle": "demo: newer"}, user("hi", ago(20)), assistant("ok", ago(19), usage=usage())]
    )
    write_transcript(SID_C, [user("this is me", ago(1)), assistant("ok", ago(1), usage=usage())])
    r = run_cli("session-digest", env={"CLAUDE_CODE_SESSION_ID": SID_C})
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert len(lines) == 2
    assert "bbbb2222" in lines[0] and "demo: newer" in lines[0] and "cache warm" in lines[0]
    assert "aaaa1111" in lines[1] and "cache cold" in lines[1]


def test_title_falls_back_to_first_prompt():
    write_transcript(SID_A, [user("<system-reminder>x</system-reminder>Refactor the   payment form", ago(5))])
    r = run_cli("session-digest")
    assert "Refactor the payment form" in r.stdout


@pytest.mark.parametrize(
    "query,code,expect",
    [
        ("aaaa1111", 0, "demo: checkout flow"),
        ("checkout FLOW", 0, "demo: checkout flow"),
        (f"demo: something else ({SID_A})", 0, "demo: checkout flow"),
        ("demo", 2, "2 sessions match"),
        ("nothing-like-this", 1, "No session matches"),
    ],
)
def test_matching(query, code, expect):
    write_transcript(SID_A, [{"type": "custom-title", "customTitle": "demo: checkout flow"}, user("a", ago(30))])
    write_transcript(SID_B, [{"type": "custom-title", "customTitle": "demo: search page"}, user("b", ago(20))])
    r = run_cli("session-digest", query)
    assert r.returncode == code, r.stdout + r.stderr
    assert expect in r.stdout
    if code == 2:
        assert "aaaa1111" in r.stdout and "bbbb2222" in r.stdout


def test_out_writes_body_and_prints_header(tmp_path):
    write_transcript(SID_A, checkout_session())
    out = tmp_path / "digest.md"
    r = run_cli("session-digest", "aaaa", "--out", str(out))
    assert r.returncode == 0, r.stderr
    assert "- Digest: " + str(out) in r.stdout
    assert "Please fix the rounding" not in r.stdout
    assert "Please fix the rounding" in out.read_text()


def test_live_worktree_state(repo, tmp_path):
    (repo / "src" / "cart.py").write_text("TOTAL = 2\n")
    gone = str(tmp_path / "code" / "app" / ".claude" / "worktrees" / "removed-one")
    recs = checkout_session(cwd=str(repo))
    recs.append(assistant([tool_use("Write", file_path=gone + "/x.py", content="")], ago(44), cwd=str(repo)))
    write_transcript(SID_A, recs)
    r = run_cli("session-digest", "aaaa")
    assert f"- {repo} on main: 0 ahead, 0 behind upstream, 1 uncommitted" in r.stdout
    assert "M src/cart.py" in r.stdout
    assert f"- {gone}: gone" in r.stdout


def test_process_state_from_registry():
    write_transcript(SID_A, checkout_session())
    write_registry(SID_A, os.getpid(), name="demo: checkout flow", proc_start=sd.rc.proc_start(os.getpid()), status="busy")
    r = run_cli("session-digest", "aaaa")
    assert f"- Process: running (pid {os.getpid()}, busy)" in r.stdout
    if sys.platform.startswith("linux"):  # only Linux start tokens are comparable; elsewhere the pid decides
        write_registry(SID_A, os.getpid(), proc_start="1")  # same pid, different start: a reused pid
        r = run_cli("session-digest", "aaaa")
        assert "- Process: not running" in r.stdout
    os.unlink(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "sessions", f"{os.getpid()}.json"))
    write_registry(SID_A, dead_pid())
    assert "- Process: not running" in run_cli("session-digest", "aaaa").stdout


def test_cache_estimates_with_injected_time():
    tz2 = dt.timezone(dt.timedelta(hours=2))
    last = dt.datetime(2026, 12, 2, 6, 0, tzinfo=dt.timezone.utc)
    info = sd.cache_info([assistant("x", last, usage=usage("1h"))])
    assert info.ttl == "1h" and info.context == 50000
    assert sd.cache_text(info, last + dt.timedelta(minutes=10)).startswith("warm, ~50 min left (1h cache, estimate)")
    assert sd.cache_text(info, last + dt.timedelta(minutes=61)).startswith("cold since")
    five = sd.cache_info([assistant("x", last, usage=usage("5m"))])
    assert sd.cache_text(five, last + dt.timedelta(minutes=4)).startswith("warm, ~1 min left (5m cache")
    assert sd.cache_text(five, last + dt.timedelta(minutes=6)).startswith("cold since")
    # A turn that only read the cache doesn't say which TTL; an older turn that wrote it does.
    read_only = {"input_tokens": 5, "cache_read_input_tokens": 9000, "cache_creation": {}}
    mixed = sd.cache_info([assistant("x", last, usage=usage("1h")), assistant("y", last, usage=read_only)])
    assert mixed.ttl == "1h" and mixed.context == 9005
    unknown = sd.cache_info([assistant("x", last, usage=read_only)])
    assert "5m cache assumed" in sd.cache_text(unknown, last + dt.timedelta(minutes=1))
    assert sd.cache_text(sd.CacheInfo(), last).startswith("unknown")
    assert sd.fmt_time(last, tz2) == "2026-12-02 08:00 GMT+2"


@pytest.mark.parametrize("hours,minutes,label", [(0, 0, "GMT"), (-5, 0, "GMT-5"), (5, 30, "GMT+5:30")])
def test_fmt_time_labels(hours, minutes, label):
    tz = dt.timezone(dt.timedelta(hours=hours, minutes=minutes if hours >= 0 else -minutes))
    assert sd.fmt_time(dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc), tz).endswith(" " + label)


def test_clip_keeps_both_ends():
    s = "A" * 100 + "B" * 100
    c = sd.clip(s, 50)
    assert c.startswith("A" * 30) and c.endswith("B" * 20) and "150 chars cut" in c


def test_no_transcripts_dir_is_an_error():
    r = run_cli("session-digest")
    assert r.returncode == 1 and "no transcripts" in r.stderr


def test_help():
    r = run_cli("session-digest", "--help")
    assert r.returncode == 0 and "Exit codes" in r.stdout


def test_worktree_paths_are_found(tmp_path):
    wt = str(tmp_path / "code" / "app" / ".claude" / "worktrees" / "cart-fix")
    recs = [user("go", ago(5)), assistant([tool_use("Edit", file_path=wt + "/src/cart.py")], ago(4))]
    write_transcript(SID_A, recs)
    r = run_cli("session-digest", "aaaa")
    assert f"- {wt}: gone" in r.stdout


def test_git_helper_survives_missing_dir(tmp_path):
    assert sd.git(str(tmp_path / "nope"), "status") is None
    git(tmp_path, "init", "-q", str(tmp_path / "r"))
    assert sd.git(str(tmp_path / "r"), "rev-parse", "--is-inside-work-tree") == "true"
