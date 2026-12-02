"""browser-lock: leases, windows, sweeps and every subcommand, against the fake CDP helper."""

from __future__ import annotations

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conftest import BIN, dead_pid  # noqa: E402


def test_help_and_usage(env):
    r = env.run("browser-lock", "--help")
    assert r.returncode == 0
    assert "Exit codes" in r.stdout and "browser_tabs select" in r.stdout
    assert env.run("browser-lock").returncode == 2
    assert env.run("browser-lock", "bogus").returncode == 2


def test_lock_opens_a_window_and_records_the_lease(env):
    r = env.run("browser-lock", "lock")
    assert r.returncode == 0, r.stderr
    assert "opened a new window" in r.stdout
    assert "browser_tabs select the tab titled 'roommates: abcdef12'" in r.stdout
    lease = env.lease()
    assert lease["state"] == "locked" and lease["state_by"] == "agent"
    assert lease["target"] == "T1" and lease["window_id"] == 101 and lease["browser"] == "B1"
    assert lease["marker"] == "roommates: abcdef12" and lease["title"] == "abcdef12"
    assert lease["pid"] == os.getpid() and lease["session"] == "abcdef12-3456-7890"
    assert env.calls("open") == [["open", "--title", "roommates: abcdef12"]]


def test_lock_title_from_flag_and_from_the_transcript(env, tmp_path):
    r = env.run("browser-lock", "lock", "--title", "demo: checkout flow")
    assert "'roommates: demo: checkout flow [abcdef12]'" in r.stdout
    proj = env.home / ".claude" / "projects" / "-tmp-demo-app"
    proj.mkdir(parents=True)
    lines = [
        {"type": "user", "message": "hi"},
        {"type": "custom-title", "customTitle": "first name"},
        "not json at all",
        {"type": "custom-title", "customTitle": "demo: settings page"},
    ]
    (proj / "ffff0000-1111.jsonl").write_text("\n".join(x if isinstance(x, str) else json.dumps(x) for x in lines) + "\n")
    r = env.run("browser-lock", "lock", env={"CLAUDE_CODE_SESSION_ID": "ffff0000-1111"})
    assert r.returncode == 0, r.stderr
    assert env.lease("ffff0000")["title"] == "demo: settings page"


def test_lock_title_honours_claude_config_dir(env, tmp_path):
    cfgdir = tmp_path / "claude-config"
    (cfgdir / "projects" / "p").mkdir(parents=True)
    (cfgdir / "projects" / "p" / "eeee1111.jsonl").write_text(json.dumps({"type": "custom-title", "customTitle": "demo: login"}) + "\n")
    env.run("browser-lock", "lock", env={"CLAUDE_CODE_SESSION_ID": "eeee1111", "CLAUDE_CONFIG_DIR": str(cfgdir)})
    assert env.lease("eeee1111")["title"] == "demo: login"


def test_relock_reuses_a_live_window_and_shows_the_marker_again(env):
    env.run("browser-lock", "lock")
    env.run("browser-lock", "say", "step one")
    r = env.run("browser-lock", "lock")
    assert "your window" in r.stdout and "for the next 60 s" in r.stdout
    assert len(env.calls("open")) == 1
    assert env.calls("retitle") == [["retitle", "--target", "T1", "--title", "roommates: abcdef12", "--ms", "60000"]]
    assert env.lease()["say"] == "step one"


def test_relock_moves_to_another_tab_when_the_marker_tab_closed(env):
    env.run("browser-lock", "lock")
    st = env.cdp_state()
    st["pages"] = [p for p in st["pages"] if p["target"] != "T1"] + [{"target": "T9", "window": 101, "url": "x", "title": "app"}]
    env.update_chrome(pages=st["pages"])
    env.run("browser-lock", "lock")
    assert env.lease()["target"] == "T9" and len(env.calls("open")) == 1


def test_relock_opens_a_new_window_when_the_old_one_is_gone(env):
    env.run("browser-lock", "lock")
    env.update_chrome(pages=[p for p in env.cdp_state()["pages"] if p["window"] != 101])
    r = env.run("browser-lock", "lock")
    assert "opened a new window" in r.stdout
    assert env.lease()["window_id"] == 102


def test_relock_after_a_chrome_restart_ignores_a_reused_window_id(env):
    env.run("browser-lock", "lock")
    env.update_chrome(browser="B2")  # same window ids, different Chrome
    r = env.run("browser-lock", "lock")
    assert "opened a new window" in r.stdout
    assert env.lease()["browser"] == "B2"


def test_lock_fails_clearly_when_chrome_is_down(env):
    env.update_chrome(up=False)
    r = env.run("browser-lock", "lock")
    assert r.returncode == 1
    assert "Chrome isn't answering" in r.stderr and "browser-up" in r.stderr
    assert env.lease() is None


def test_lock_reports_cdp_errors(env):
    env.update_chrome(fail="pages")
    r = env.run("browser-lock", "lock")
    assert r.returncode == 1 and "simulated failure" in r.stderr


def test_lock_sweeps_dead_sessions_and_closes_their_windows(env):
    env.update_chrome(pages=env.cdp_state()["pages"] + [{"target": "D1", "window": 7, "url": "x", "title": "dead"}])
    env.write_lease("deadbeef", pid=dead_pid(), browser="B1", window_id=7, target="D1", title="demo: old run")
    env.write_lease("gone0000", pid=dead_pid(), browser="B0", window_id=8, target="G1", title="demo: older run")
    env.write_lease("alive000", pid=os.getpid(), browser="B1", window_id=9, target="A1", title="demo: other session")
    r = env.run("browser-lock", "lock")
    assert r.returncode == 0
    assert "swept: demo: old run (its session has exited; closed the window (1 tab(s)))" in r.stderr
    assert "swept: demo: older run (its session has exited; window gone (Chrome restarted))" in r.stderr
    assert env.lease("deadbeef") is None and env.lease("gone0000") is None
    assert env.lease("alive000") is not None
    assert env.calls("close-window") == [["close-window", "--window", "7"]]


def test_lock_dry_run_changes_nothing(env):
    env.write_lease("deadbeef", pid=dead_pid(), browser="B1", window_id=7, target="D1")
    r = env.run("browser-lock", "--dry-run", "lock")
    assert "would sweep: deadbeef" in r.stdout and "would open a new window" in r.stdout
    assert env.lease() is None and env.lease("deadbeef") is not None
    assert env.calls("open") == []
    r = env.run("browser-lock", "lock", "--dry-run")  # after the subcommand works too
    assert "would open" in r.stdout


def test_unlock_and_the_human_taking_control(env):
    assert env.run("browser-lock", "unlock").returncode == 1
    env.run("browser-lock", "lock")
    r = env.run("browser-lock", "unlock")
    assert r.returncode == 0 and env.lease()["state"] == "unlocked" and env.lease()["state_by"] == "agent"
    assert env.run("browser-lock", "lock").returncode == 0  # the agent's own unlock: lock takes it back
    assert env.run("browser-lock", "pill-state", "abcdef12", "unlocked").returncode == 0
    assert env.lease()["state_by"] == "human"
    r = env.run("browser-lock", "lock")
    assert r.returncode == 1 and "Take control" in r.stderr and "--take" in r.stderr
    assert env.run("browser-lock", "lock", "--take").returncode == 0
    assert env.lease()["state"] == "locked"


def test_say_normalises_truncates_and_clears(env):
    r = env.run("browser-lock", "say", "early")
    assert r.returncode == 0 and "not shown" in r.stdout
    env.run("browser-lock", "lock")
    assert env.run("browser-lock", "say", "Checking", "  the\tcart  ").stdout.strip() == "ok"
    assert env.lease()["say"] == "Checking the cart"
    env.run("browser-lock", "say", "x" * 200)
    assert len(env.lease()["say"]) == 80 and env.lease()["say"].endswith("…")
    env.run("browser-lock", "say")
    assert env.lease()["say"] == ""
    env.run("browser-lock", "unlock")
    assert "once the window is locked again" in env.run("browser-lock", "say", "later").stdout
    assert "would show" in env.run("browser-lock", "--dry-run", "say", "x").stdout


def test_stop_closes_the_window_and_releases_the_lease(env):
    assert "nothing to stop" in env.run("browser-lock", "stop").stdout
    env.update_chrome(pages=env.cdp_state()["pages"] + [{"target": "O1", "window": 50, "url": "x", "title": "other"}])
    env.run("browser-lock", "lock")
    assert "would release the lease and close the window" in env.run("browser-lock", "--dry-run", "stop").stdout
    r = env.run("browser-lock", "stop")
    assert r.returncode == 0 and "closed the window" in r.stdout
    assert env.lease() is None
    assert env.calls("close-window") == [["close-window", "--window", "101"]]


def test_stop_keep_and_stop_for_another_session(env):
    env.run("browser-lock", "lock")
    r = env.run("browser-lock", "stop", "--keep")
    assert "kept the window" in r.stdout and env.calls("close-window") == []
    env.run("browser-lock", "lock", env={"CLAUDE_CODE_SESSION_ID": "12345678-aaaa"})
    r = env.run("browser-lock", "stop", "--session", "12345678-aaaa")
    assert r.returncode == 0 and env.lease("12345678") is None


def test_stop_blanks_chromes_last_window(env):
    env.chrome(pages=[])
    env.run("browser-lock", "lock")
    r = env.run("browser-lock", "stop")
    assert "blanked the window" in r.stdout
    assert env.cdp_state()["pages"][0]["url"] == "about:blank"


def test_stop_with_chrome_down_still_releases(env):
    env.run("browser-lock", "lock")
    env.update_chrome(up=False)
    r = env.run("browser-lock", "stop")
    assert r.returncode == 0 and "Chrome not running" in r.stdout and env.lease() is None


def test_status_reports_each_case(env):
    assert env.run("browser-lock", "status").stdout.startswith("off:")
    env.run("browser-lock", "lock")
    r = env.run("browser-lock", "status")
    assert r.stdout.startswith("locked:") and "window open" in r.stdout
    d = json.loads(env.run("browser-lock", "status", "--json").stdout)
    assert d["state"] == "locked" and d["window"] == "open" and d["lease"]["window_id"] == 101
    env.update_chrome(pages=[])
    assert "window closed" in env.run("browser-lock", "status").stdout
    env.update_chrome(up=False)
    assert "window chrome down" in env.run("browser-lock", "status").stdout
    env.run("browser-lock", "pill-state", "abcdef12", "unlocked")
    assert "unlocked (human has it)" in env.run("browser-lock", "status").stdout


def test_leases_lists_live_ones_only(env):
    assert "free" in env.run("browser-lock", "leases").stdout
    env.run("browser-lock", "lock", "--title", "demo: checkout flow")
    env.run("browser-lock", "say", "Paying")
    env.write_lease("deadbeef", pid=dead_pid(), browser="B1", window_id=7, title="demo: old run")
    out = env.run("browser-lock", "leases").stdout
    assert "demo: checkout flow [abcdef12] locked since" in out and "step: Paying (this session)" in out
    assert "old run" not in out
    rows = json.loads(env.run("browser-lock", "leases", "--json").stdout)
    assert [r["key"] for r in rows] == ["abcdef12"]


def test_window_names_the_marker(env):
    r = env.run("browser-lock", "window")
    assert r.returncode == 1 and r.stdout.strip() == "none"
    env.run("browser-lock", "lock")
    assert env.run("browser-lock", "window").stdout.strip() == "roommates: abcdef12 target T1 window 101"


def test_pill_state_validates(env):
    assert env.run("browser-lock", "pill-state", "abcdef12", "sideways").returncode == 2
    assert env.run("browser-lock", "pill-state", "nobody00", "unlocked").returncode == 1


def test_outside_claude_code_the_key_is_manual(env):
    r = env.run("browser-lock", "lock", env={"CLAUDE_CODE_SESSION_ID": "", "CLAUDE_PID": ""})
    assert r.returncode == 0
    lease = env.lease("manual")
    assert lease is not None and lease["marker"] == "roommates: manual"


def test_bad_config_is_a_clear_error(env):
    env.config({"cdp_port": "lots"})
    r = env.run("browser-lock", "status")
    assert r.returncode == 1 and "cdp_port must be a whole number" in r.stderr


def test_two_sessions_locking_at_once_get_two_windows(env):
    procs = [
        subprocess.Popen(
            [sys.executable, os.path.join(BIN, "browser-lock"), "lock"],
            env={**os.environ, "CLAUDE_CODE_SESSION_ID": sid},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for sid in ("11111111-a", "22222222-b", "33333333-c")
    ]
    for p in procs:
        assert p.wait(30) == 0, p.stderr.read()
    windows = {env.lease(k)["window_id"] for k in ("11111111", "22222222", "33333333")}
    assert len(windows) == 3
    assert len(env.calls("open")) == 3
