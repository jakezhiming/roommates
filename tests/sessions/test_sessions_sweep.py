"""worktree-sweep on temp repos with a local bare remote. Process tables and live transcripts are
injected, so nothing on the real machine is looked at or touched."""

import importlib.util
import os
import time

import pytest

_spec = importlib.util.spec_from_file_location("sessions_helpers_sweep", os.path.join(os.path.dirname(__file__), "conftest.py"))
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)
git = h.git

ws = h.load_cli("worktree-sweep")
GLOBS = [".claude/worktrees/*"]
LATER = time.time() + 3 * 3600  # "now" for the quiet check: three hours from now


def add_wt(repo, slug, start="origin/main"):
    path = repo / ".claude" / "worktrees" / slug
    git(repo, "worktree", "add", "-q", "-b", f"feat/{slug}", str(path), start)
    return path


def run(repo, dry_run=False, procs=(), transcripts=(), now=LATER, min_age=60):
    return ws.sweep([str(repo)], GLOBS, min_age, dry_run, procs=list(procs), transcripts=list(transcripts), now=now)


def line_for(lines, slug):
    hits = [x for x in lines if f"/{slug}" in x]
    assert len(hits) == 1, lines
    return hits[0]


def test_removes_clean_pushed_quiet_worktree_and_keeps_branch(repo):
    wt = add_wt(repo, "done")
    lines = run(repo)
    assert line_for(lines, "done").startswith("removed ")
    assert not wt.exists()
    assert "done" not in git(repo, "worktree", "list")
    assert git(repo, "branch", "--list", "feat/done")


def test_dry_run_changes_nothing(repo):
    wt = add_wt(repo, "done")
    lines = run(repo, dry_run=True)
    assert line_for(lines, "done").startswith("would remove ")
    assert wt.exists()


def test_keeps_dirty(repo):
    wt = add_wt(repo, "dirty")
    (wt / "notes.txt").write_text("unsaved idea\n")
    assert "uncommitted changes" in line_for(run(repo), "dirty")
    assert wt.exists()


def test_keeps_unpushed(repo):
    wt = add_wt(repo, "unpushed")
    (wt / "README.md").write_text("changed\n")
    git(wt, "commit", "-q", "-am", "local only")
    assert "not on any remote branch" in line_for(run(repo), "unpushed")
    assert wt.exists()


def test_keeps_locked(repo):
    wt = add_wt(repo, "locked")
    git(repo, "worktree", "lock", str(wt))
    assert line_for(run(repo), "locked").endswith(": locked")
    assert wt.exists()


def test_keeps_recently_changed(repo):
    wt = add_wt(repo, "fresh")
    assert "changed 0 min ago" in line_for(run(repo, now=time.time()), "fresh")
    assert wt.exists()


def test_keeps_recently_changed_ignored_file(repo):
    (repo / ".gitignore").write_text("build/\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore build")
    git(repo, "push", "-q")
    wt = add_wt(repo, "building")
    old = time.time() - 3 * 3600
    for root, dirs, files in os.walk(wt):
        for n in dirs + files:
            os.utime(os.path.join(root, n), (old, old), follow_symlinks=False)
    gitdir = git(wt, "rev-parse", "--absolute-git-dir")
    for f in ("index", "HEAD", "logs/HEAD"):
        os.utime(os.path.join(gitdir, f), (old, old))
    os.utime(wt, (old, old))
    assert line_for(run(repo, dry_run=True, now=time.time()), "building").startswith("would remove")
    (wt / "build").mkdir()
    (wt / "build" / "out.log").write_text("a dev server writes here\n")
    os.utime(wt / "build", (old, old))
    assert "changed 0 min ago" in line_for(run(repo, now=time.time()), "building")


@pytest.mark.parametrize("where", ["cwd", "cmdline"])
def test_keeps_in_use(repo, where):
    wt = add_wt(repo, "inuse")
    proc = (4242, str(wt / "src"), "node server.js") if where == "cwd" else (4242, "/", f"vim {wt}/README.md")
    line = line_for(run(repo, procs=[proc]), "inuse")
    assert "in use, pid 4242" in line
    assert wt.exists()


def test_keeps_when_processes_cannot_be_listed(repo, monkeypatch):
    wt = add_wt(repo, "unknown")
    monkeypatch.setattr(ws, "process_table", lambda: None)
    lines = ws.sweep([str(repo)], GLOBS, 60, False, procs=None, transcripts=[], now=LATER)
    assert "can't list processes" in line_for(lines, "unknown")
    assert wt.exists()


@pytest.mark.parametrize("form", ["absolute", "relative"])
def test_keeps_when_live_session_mentions_it(repo, tmp_path, form):
    wt = add_wt(repo, "mentioned")
    t = tmp_path / "live.jsonl"
    named = str(wt) if form == "absolute" else "cd .claude/worktrees/mentioned && npm test"
    t.write_text('{"type":"user","message":{"content":"' + named + '"}}\n')
    line = line_for(run(repo, transcripts=[("demo: checkout flow", str(t))]), "mentioned")
    assert "live session 'demo: checkout flow' mentions it" in line
    assert wt.exists()


def test_node_modules_symlink_is_unlinked_then_removed(repo, tmp_path):
    shared = tmp_path / "shared_node_modules"
    (shared / "left-pad").mkdir(parents=True)
    wt = add_wt(repo, "linked")
    os.symlink(shared, wt / "node_modules")
    assert line_for(run(repo), "linked").startswith("removed ")
    assert not wt.exists()
    assert (shared / "left-pad").is_dir(), "the symlink target must survive"


def test_real_node_modules_dir_counts_as_dirty(repo):
    wt = add_wt(repo, "realdir")
    (wt / "node_modules").mkdir()
    (wt / "node_modules" / "x.js").write_text("")
    assert "uncommitted changes" in line_for(run(repo), "realdir")


def test_out_of_scope_and_main_checkout_untouched(repo, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    git(repo, "worktree", "add", "-q", "-b", "feat/elsewhere", str(elsewhere), "origin/main")
    lines = run(repo)
    assert lines == []
    assert elsewhere.exists() and (repo / "README.md").exists()


def test_absolute_glob(repo, tmp_path):
    scratch = tmp_path / "scratch" / "wt1"
    git(repo, "worktree", "add", "-q", "-b", "feat/wt1", str(scratch), "origin/main")
    lines = ws.sweep([str(repo)], [str(tmp_path / "scratch" / "*")], 60, True, procs=[], transcripts=[], now=LATER)
    assert line_for(lines, "wt1").startswith("would remove")


def test_missing_directory_is_pruned(repo):
    import shutil

    wt = add_wt(repo, "vanished")
    shutil.rmtree(wt)
    assert "pruned" in line_for(run(repo), "vanished")
    assert "vanished" not in git(repo, "worktree", "list")


def test_never_uses_force(repo, monkeypatch):
    calls = []
    real = ws.git

    def spy(cwd, *args, **kw):
        calls.append(args)
        return real(cwd, *args, **kw)

    monkeypatch.setattr(ws, "git", spy)
    add_wt(repo, "a")
    b = add_wt(repo, "b")
    (b / "x").write_text("dirty")
    run(repo)
    assert any(a[:2] == ("worktree", "remove") for a in calls)
    assert not any("--force" in a or "-f" in a for a in calls)


def test_refused_removal_restores_symlinks(repo, tmp_path, monkeypatch):
    shared = tmp_path / "nm"
    shared.mkdir()
    wt = add_wt(repo, "refused")
    os.symlink(shared, wt / "node_modules")
    real = ws.git

    def refuse(cwd, *args, **kw):
        if args[:2] == ("worktree", "remove"):
            return 1, "", "fatal: pretend refusal"
        return real(cwd, *args, **kw)

    monkeypatch.setattr(ws, "git", refuse)
    assert "refused (fatal: pretend refusal)" in line_for(run(repo), "refused")
    assert os.path.islink(wt / "node_modules")


def test_live_transcripts_from_registry(tmp_path):
    cdir = os.environ["CLAUDE_CONFIG_DIR"]
    live = h.write_transcript("1111aaaa-0000-4000-8000-000000000001", [])
    h.write_transcript("2222bbbb-0000-4000-8000-000000000002", [])
    h.write_registry("1111aaaa-0000-4000-8000-000000000001", os.getpid(), name="demo: live", proc_start=ws.rc.proc_start(os.getpid()))
    h.write_registry("2222bbbb-0000-4000-8000-000000000002", h.dead_pid(), name="demo: dead")
    assert ws.live_transcripts(cdir, time.time(), 3600) == [("demo: live", live)]


def test_live_transcripts_without_registry_uses_recent_files():
    cdir = os.environ["CLAUDE_CONFIG_DIR"]
    recent = h.write_transcript("3333cccc-0000-4000-8000-000000000003", [])
    old = h.write_transcript("4444dddd-0000-4000-8000-000000000004", [])
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    assert ws.live_transcripts(cdir, time.time(), 3600) == [("3333cccc", recent)]


def test_find_repos(tmp_path, repo):
    (tmp_path / "code" / "not-a-repo").mkdir()
    add_wt(repo, "x")
    assert ws.find_repos([str(tmp_path / "code")]) == [os.path.realpath(repo)]
    assert ws.find_repos([str(repo)]) == [os.path.realpath(repo)]


def test_cli_no_roots_does_nothing():
    r = h.run_cli("worktree-sweep")
    assert r.returncode == 0 and "nothing to sweep" in r.stdout


def test_cli_dry_run_then_real_run_logs(repo, tmp_path):
    wt = add_wt(repo, "cli")
    root = str(tmp_path / "code")
    r = h.run_cli("worktree-sweep", "--root", root, "--dry-run", "--min-age", "0", cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert "would remove" in r.stdout and wt.exists()
    log = os.path.join(os.environ["XDG_CACHE_HOME"], "roommates", "worktree-sweep.log")
    assert not os.path.exists(log)
    r = h.run_cli("worktree-sweep", "--root", root, "--min-age", "0", cwd=str(tmp_path))
    assert r.returncode == 0 and "removed" in r.stdout and not wt.exists()
    with open(log, encoding="utf-8") as fh:
        assert "removed" in fh.read()


def test_cli_roots_from_config(repo, tmp_path):
    add_wt(repo, "cfg")
    h.write_config(f'[sessions]\nworktree_roots = ["{tmp_path / "code"}"]\nsweep_min_age_minutes = 0\n')
    r = h.run_cli("worktree-sweep", "--dry-run", cwd=str(tmp_path))
    assert r.returncode == 0 and "would remove" in r.stdout


@pytest.mark.parametrize(
    "cfg,msg",
    [
        ("[sessions]\nworktree_roots = 3\n", "worktree_roots"),
        ('[sessions]\nworktree_roots = ["/x"]\nsweep_min_age_minutes = "soon"\n', "sweep_min_age_minutes"),
        ('[sessions]\nworktree_roots = ["/x"]\nworktree_globs = "a"\n', "worktree_globs"),
        ("[sessions\n", "bad config"),
    ],
)
def test_cli_bad_config(cfg, msg):
    h.write_config(cfg)
    r = h.run_cli("worktree-sweep")
    assert r.returncode == 1 and msg in r.stderr


def test_help():
    r = h.run_cli("worktree-sweep", "--help")
    assert r.returncode == 0 and "never --force" in r.stdout


def test_user_of_matches_prefix_not_sibling(tmp_path):
    wt = str(tmp_path / "wt")
    assert ws.user_of(wt, [(1, wt + "-other", "bash")]) is None
    assert ws.user_of(wt, [(1, wt, "bash")])
    assert ws.user_of(wt, [(1, "/", "tail -f " + wt + "/log")])


def test_process_table_reads_this_system():
    procs = ws.process_table()
    if procs is None:
        pytest.skip("process listing not available here")
    assert any(pid == os.getppid() for pid, _, _ in procs)
