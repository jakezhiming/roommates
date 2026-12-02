"""worktree-move in both directions on temp repos: tracked, staged, deleted, binary and untracked
files, path filters, refusals, and that the shared stash is never touched."""

import importlib.util
import os
import pathlib

import pytest

_spec = importlib.util.spec_from_file_location("sessions_helpers_move", os.path.join(os.path.dirname(__file__), "conftest.py"))
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)
git = h.git


def move(repo, *args):
    return h.run_cli("worktree-move", "-C", str(repo), *args)


def make_changes(repo):
    """One of each kind of change in the main checkout."""
    (repo / "src" / "cart.py").write_text("TOTAL = 2\n")  # modified
    (repo / "logo.bin").write_bytes(b"\x00\xff\x10new-logo")  # modified binary
    git(repo, "rm", "-q", "old.txt")  # deleted (staged)
    (repo / "staged.txt").write_text("staged new file\n")
    git(repo, "add", "staged.txt")  # added (staged)
    (repo / "src" / "new").mkdir()
    (repo / "src" / "new" / "util.py").write_text("def f(): pass\n")  # untracked, nested
    (repo / "icon.bin").write_bytes(bytes(range(256)))  # untracked binary


def status(repo):
    """`git status --porcelain` without the worktrees nested under .claude/ (not ignored here,
    as in a repo that never added them to .gitignore)."""
    return "\n".join(x for x in git(repo, "status", "--porcelain").splitlines() if not x.endswith(".claude/"))


def stash_list(repo):
    return git(repo, "stash", "list")


def test_out_moves_everything_and_cleans_main(repo):
    (repo / "theirs.txt").write_text("another session's stash\n")
    git(repo, "stash", "push", "-q", "--include-untracked", "-m", "another session")
    stash_before = stash_list(repo)
    make_changes(repo)
    r = move(repo, "out", "cart-fix")
    assert r.returncode == 0, r.stderr
    wt = repo / ".claude" / "worktrees" / "cart-fix"
    assert git(wt, "rev-parse", "--abbrev-ref", "HEAD") == "feat/cart-fix"
    assert (wt / "src" / "cart.py").read_text() == "TOTAL = 2\n"
    assert (wt / "logo.bin").read_bytes() == b"\x00\xff\x10new-logo"
    assert not (wt / "old.txt").exists()
    assert (wt / "staged.txt").read_text() == "staged new file\n"
    assert (wt / "src" / "new" / "util.py").exists()
    assert (wt / "icon.bin").read_bytes() == bytes(range(256))
    # The main checkout is back to HEAD for every moved path, and nothing is left over.
    assert status(repo) == ""
    assert (repo / "old.txt").exists() and not (repo / "src" / "new").exists()
    assert stash_list(repo) == stash_before
    assert "backup: " in r.stdout and "continue in" in r.stdout


def test_out_only_named_paths(repo):
    make_changes(repo)
    r = move(repo, "out", "only-cart", "src/", "--type", "fix")
    assert r.returncode == 0, r.stderr
    wt = repo / ".claude" / "worktrees" / "only-cart"
    assert git(wt, "rev-parse", "--abbrev-ref", "HEAD") == "fix/only-cart"
    assert (wt / "src" / "cart.py").read_text() == "TOTAL = 2\n"
    assert (wt / "logo.bin").read_bytes() == b"\x00\x01\x02logo"
    left = status(repo)
    assert "src/" not in left and "logo.bin" in left and "icon.bin" in left


def test_out_dry_run_changes_nothing(repo):
    make_changes(repo)
    before = status(repo)
    r = move(repo, "out", "dry", "--dry-run")
    assert r.returncode == 0 and "would move" in r.stdout
    assert status(repo) == before
    assert not (repo / ".claude" / "worktrees" / "dry").exists()
    assert not git(repo, "branch", "--list", "feat/dry")


@pytest.mark.parametrize("case", ["clean", "slug-exists", "branch-exists", "bad-slug"])
def test_out_refusals_leave_main_alone(repo, case):
    if case != "clean":
        make_changes(repo)
    slug = "taken"
    if case == "slug-exists":
        (repo / ".claude" / "worktrees" / "taken").mkdir(parents=True)
    if case == "branch-exists":
        git(repo, "branch", "feat/taken")
    if case == "bad-slug":
        slug = "../escape"
    before = status(repo)
    r = move(repo, "out", slug)
    assert r.returncode == 1, r.stdout
    assert status(repo) == before
    if case == "clean":
        assert "no uncommitted changes" in r.stderr


def test_out_onto_another_base_with_three_way(repo):
    git(repo, "checkout", "-q", "-b", "other")
    (repo / "README.md").write_text("demo app\nmore docs\n")
    git(repo, "commit", "-q", "-am", "docs on other")
    git(repo, "checkout", "-q", "main")
    (repo / "src" / "cart.py").write_text("TOTAL = 3\n")
    r = move(repo, "out", "on-other", "--base", "other")
    assert r.returncode == 0, r.stderr
    wt = repo / ".claude" / "worktrees" / "on-other"
    assert (wt / "README.md").read_text() == "demo app\nmore docs\n"
    assert (wt / "src" / "cart.py").read_text() == "TOTAL = 3\n"
    assert git(wt, "diff", "--cached", "--name-only") == "", "changes arrive unstaged"
    assert status(repo) == ""


def test_out_conflicting_base_is_refused_and_rolled_back(repo):
    git(repo, "checkout", "-q", "-b", "other")
    (repo / "src" / "cart.py").write_text("TOTAL = 99\n")
    git(repo, "commit", "-q", "-am", "conflicting")
    git(repo, "checkout", "-q", "main")
    (repo / "src" / "cart.py").write_text("TOTAL = 3\n")
    r = move(repo, "out", "clash", "--base", "other")
    assert r.returncode == 1 and "don't apply" in r.stderr
    assert (repo / "src" / "cart.py").read_text() == "TOTAL = 3\n"
    assert not (repo / ".claude" / "worktrees" / "clash").exists()
    assert not git(repo, "branch", "--list", "feat/clash")


def made_worktree(repo, slug="back-demo"):
    wt = repo / ".claude" / "worktrees" / slug
    git(repo, "worktree", "add", "-q", "-b", f"feat/{slug}", str(wt), "HEAD")
    (wt / "src" / "cart.py").write_text("TOTAL = 5\n")
    git(wt, "commit", "-q", "-am", "local commit")
    (wt / "README.md").write_text("demo app, edited\n")  # uncommitted
    (wt / "assets").mkdir()
    (wt / "assets" / "pic.bin").write_bytes(b"\x89PNG\x00\x00")  # untracked binary
    return wt


def test_back_brings_commits_and_changes_and_removes_worktree(repo, tmp_path):
    wt = made_worktree(repo)
    shared = tmp_path / "nm"
    shared.mkdir()
    os.symlink(shared, wt / "node_modules")
    stash_before = stash_list(repo)
    r = move(repo, "back", "back-demo")
    assert r.returncode == 0, r.stderr
    assert "1 local commit(s) become uncommitted changes" in r.stdout
    assert (repo / "src" / "cart.py").read_text() == "TOTAL = 5\n"
    assert (repo / "README.md").read_text() == "demo app, edited\n"
    assert (repo / "assets" / "pic.bin").read_bytes() == b"\x89PNG\x00\x00"
    assert not (repo / "node_modules").exists()
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert git(repo, "log", "-1", "--format=%s") == "init", "nothing committed in the main checkout"
    assert not wt.exists() and shared.is_dir()
    assert git(repo, "branch", "--list", "feat/back-demo"), "branch kept"
    assert stash_list(repo) == stash_before


def test_back_from_inside_worktree_with_keep(repo):
    wt = made_worktree(repo, "inside")
    r = h.run_cli("worktree-move", "back", "--keep-worktree", cwd=str(wt / "src"))
    assert r.returncode == 0, r.stderr
    assert wt.exists() and (repo / "README.md").read_text() == "demo app, edited\n"


def test_back_dry_run(repo):
    wt = made_worktree(repo, "dry-back")
    r = move(repo, "back", "dry-back", "--dry-run")
    assert r.returncode == 0 and "would bring" in r.stdout and "then remove" in r.stdout
    assert status(repo) == "" and wt.exists()


@pytest.mark.parametrize("case", ["dirty-same-path", "untracked-exists", "not-a-worktree", "patch-conflict"])
def test_back_refusals_change_nothing(repo, case):
    wt = made_worktree(repo, "refuse")
    target = "refuse"
    if case == "dirty-same-path":
        (repo / "README.md").write_text("the human's own edit\n")
    if case == "untracked-exists":
        (repo / "assets").mkdir()
        (repo / "assets" / "pic.bin").write_bytes(b"theirs")
    if case == "not-a-worktree":
        target = "no-such-slug"
    if case == "patch-conflict":
        (repo / "src" / "cart.py").write_text("TOTAL = 7\n")
        git(repo, "commit", "-q", "-am", "main moved on")
    before = status(repo)
    r = move(repo, "back", target)
    assert r.returncode == 1, r.stdout
    assert status(repo) == before
    assert wt.exists() and (wt / "README.md").read_text() == "demo app, edited\n"


def test_back_nothing_to_bring(repo):
    wt = repo / ".claude" / "worktrees" / "empty"
    git(repo, "worktree", "add", "-q", "-b", "feat/empty", str(wt), "HEAD")
    r = move(repo, "back", "empty")
    assert r.returncode == 1 and "no work" in r.stderr


def test_back_needs_a_target_from_main(repo):
    made_worktree(repo, "x")
    r = move(repo, "back")
    assert r.returncode == 1 and "name the worktree" in r.stderr


def test_round_trip_is_lossless(repo):
    make_changes(repo)
    snapshot = {p: (repo / p).read_bytes() for p in ("src/cart.py", "logo.bin", "staged.txt", "src/new/util.py", "icon.bin")}
    assert move(repo, "out", "trip").returncode == 0
    r = move(repo, "back", "trip")
    assert r.returncode == 0, r.stderr
    for p, data in snapshot.items():
        assert (repo / p).read_bytes() == data, p
    assert not (repo / "old.txt").exists()


def test_bad_worktree_dir_config(repo):
    h.write_config('[sessions]\nworktree_dir = "../outside"\n')
    r = move(repo, "out", "x")
    assert r.returncode == 1 and "worktree_dir" in r.stderr


def test_not_a_repo(tmp_path):
    r = h.run_cli("worktree-move", "-C", str(tmp_path), "out", "x")
    assert r.returncode == 1 and "not inside a git repo" in r.stderr


def test_usage_and_help():
    assert h.run_cli("worktree-move").returncode == 2
    r = h.run_cli("worktree-move", "--help")
    assert r.returncode == 0 and "Exit codes" in r.stdout


def test_out_leaves_other_worktrees_alone(repo):
    other = repo / ".claude" / "worktrees" / "other-task"
    git(repo, "worktree", "add", "-q", "-b", "feat/other-task", str(other), "HEAD")
    (other / "theirs.txt").write_text("another session's work\n")
    (repo / "src" / "cart.py").write_text("TOTAL = 2\n")
    r = move(repo, "out", "mine")
    assert r.returncode == 0, r.stderr
    assert ".claude/worktrees/other-task" not in r.stdout
    assert (other / "theirs.txt").read_text() == "another session's work\n"


def test_out_moves_a_staged_rename(repo):
    git(repo, "mv", "README.md", "DOCS.md")
    r = move(repo, "out", "rename")
    assert r.returncode == 0, r.stderr
    wt = repo / ".claude" / "worktrees" / "rename"
    assert (wt / "DOCS.md").read_text() == "demo app\n" and not (wt / "README.md").exists()
    assert (repo / "README.md").exists() and not (repo / "DOCS.md").exists()
    assert status(repo) == ""


def ignoring_repo(repo):
    """The repo with a committed .gitignore, as most real ones have."""
    (repo / ".gitignore").write_text(".env.local\n*.log\ncerts/\nnode_modules/\ndist/\n.claude/\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore")
    return repo


def backup_of(r):
    return [x.split("backup: ", 1)[1] for x in r.stdout.splitlines() if x.startswith("backup: ")][0]


def test_back_brings_ignored_files_and_leaves_rebuildable_dirs(repo):
    """A .env.local made in the worktree used to vanish with `git worktree remove --force`."""
    wt = made_worktree(ignoring_repo(repo), "ign")
    (wt / ".env.local").write_text("API_KEY=dev\n")
    (wt / "certs").mkdir()
    (wt / "certs" / "dev.pem").write_text("cert\n")
    (wt / "debug.log").write_text("log\n")
    (wt / "node_modules" / "pkg").mkdir(parents=True)
    (wt / "node_modules" / "pkg" / "index.js").write_text("x\n")
    (wt / "dist").mkdir()
    (wt / "dist" / "app.js").write_text("built\n")
    dry = move(repo, "back", "ign", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "    .env.local (ignored)" in dry.stdout and "    certs/dev.pem (ignored)" in dry.stdout
    assert "left behind, removed with the worktree" in dry.stdout and "dist/, node_modules/" in dry.stdout
    assert not (repo / ".env.local").exists()
    r = move(repo, "back", "ign")
    assert r.returncode == 0, r.stderr
    assert (repo / ".env.local").read_text() == "API_KEY=dev\n"
    assert (repo / "certs" / "dev.pem").read_text() == "cert\n" and (repo / "debug.log").exists()
    assert not (repo / "node_modules").exists() and not (repo / "dist").exists()
    assert not wt.exists()
    b = backup_of(r)
    assert pathlib.Path(b, "ignored", ".env.local").read_text() == "API_KEY=dev\n"


def test_back_refuses_an_ignored_file_that_differs_unless_dropped(repo):
    wt = made_worktree(ignoring_repo(repo), "ign2")
    (repo / ".env.local").write_text("API_KEY=main\n")
    (wt / ".env.local").write_text("API_KEY=worktree\n")
    r = move(repo, "back", "ign2")
    assert r.returncode == 1 and ".env.local" in r.stderr and "--drop-ignored" in r.stderr
    assert status(repo) == "" and wt.exists()
    r = move(repo, "back", "ign2", "--drop-ignored")
    assert r.returncode == 0, r.stderr
    assert "    .env.local (ignored, to the backup only)" in r.stdout
    assert (repo / ".env.local").read_text() == "API_KEY=main\n"
    assert pathlib.Path(backup_of(r), "ignored", ".env.local").read_text() == "API_KEY=worktree\n"


def test_back_skips_an_ignored_file_the_main_checkout_already_has(repo):
    wt = made_worktree(ignoring_repo(repo), "ign3")
    for d in (repo, wt):
        (d / ".env.local").write_text("same\n")
    r = move(repo, "back", "ign3")
    assert r.returncode == 0, r.stderr
    assert "(ignored" not in r.stdout


def test_back_with_only_an_ignored_file_brings_it(repo):
    wt = repo / ".claude" / "worktrees" / "env-only"
    git(ignoring_repo(repo), "worktree", "add", "-q", "-b", "feat/env-only", str(wt), "HEAD")
    (wt / ".env.local").write_text("only this\n")
    r = move(repo, "back", "env-only")
    assert r.returncode == 0, r.stderr
    assert (repo / ".env.local").read_text() == "only this\n" and not wt.exists()


def test_back_skip_list_comes_from_config(repo):
    h.write_config('[sessions]\nmove_skip_ignored = ["certs"]\n')
    wt = made_worktree(ignoring_repo(repo), "ign4")
    (wt / "certs").mkdir()
    (wt / "certs" / "dev.pem").write_text("cert\n")
    (wt / "dist").mkdir()
    (wt / "dist" / "app.js").write_text("built\n")
    r = move(repo, "back", "ign4", "--keep-worktree")
    assert r.returncode == 0, r.stderr
    assert not (repo / "certs").exists() and (repo / "dist" / "app.js").exists()
    h.write_config('[sessions]\nmove_skip_ignored = "node_modules"\n')
    r = move(repo, "back", "ign4", "--dry-run")
    assert r.returncode == 1 and "move_skip_ignored" in r.stderr
