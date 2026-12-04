"""`roommates link`: shims that find the current plugin install at run time."""

from __future__ import annotations

import os
import shutil
import subprocess

import core_shims
import pytest

SHELLCHECK = shutil.which("shellcheck")  # looked up before the fixtures narrow PATH


def run_shim(env, shell: str, shim: str, *args, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [shell, shim, *args], input=stdin, capture_output=True, text=True, env=env.subprocess_env(), timeout=30, check=False
    )


@pytest.fixture
def alpha(env):
    path = env.make_plugin("roommates-alpha", "1.0.0", clis=("alpha-cli", "alpha-two"))
    env.install("roommates-alpha", path)
    return path


def test_link_creates_shims_that_run(env, alpha, cli):
    code, out, err = cli("link")
    assert code == 0, err
    assert "link  ~/.local/bin/alpha-cli -> roommates-alpha" in out
    assert "is not on your PATH" in out and 'export PATH="$HOME/.local/bin:$PATH"' in out
    shim = os.path.join(env.bin_dir, "alpha-cli")
    assert os.access(shim, os.X_OK)
    assert os.path.exists(os.path.join(env.bin_dir, "roommates"))  # the core CLI itself
    r = run_shim(env, "sh", shim, "one", "two words")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "roommates-alpha 1.0.0 alpha-cli one two words\n"


@pytest.mark.parametrize("shell", ["sh", "dash", "bash"])
def test_shim_follows_plugin_updates(env, alpha, cli, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} not installed")
    cli("link")
    shim = os.path.join(env.bin_dir, "alpha-cli")
    assert run_shim(env, shell, shim).stdout.startswith("roommates-alpha 1.0.0 ")
    newer = env.make_plugin("roommates-alpha", "1.1.0", clis=("alpha-cli",))
    env.install("roommates-alpha", newer)
    shutil.rmtree(alpha)  # Claude Code drops the old version folder
    assert run_shim(env, shell, shim).stdout.startswith("roommates-alpha 1.1.0 ")


def test_shim_uses_newest_cache_without_installed_json(env, cli):
    env.make_plugin("roommates-alpha", "1.0.0", clis=("alpha-cli",))
    cli("link")
    env.make_plugin("roommates-alpha", "1.2.0", clis=("alpha-cli",))
    r = run_shim(env, "sh", os.path.join(env.bin_dir, "alpha-cli"))
    assert r.stdout.startswith("roommates-alpha 1.2.0 ")


def test_shim_fails_clearly_after_uninstall(env, alpha, cli):
    cli("link")
    env.uninstall("roommates-alpha")
    r = run_shim(env, "sh", os.path.join(env.bin_dir, "alpha-cli"))
    assert r.returncode == 127
    assert "roommates shim: roommates-alpha is not installed" in r.stderr
    assert r.stdout == ""


def test_link_finds_codex_installs(env, cli):
    """A plugin installed only by Codex gets shims that follow Codex's updates and fail clearly
    after `codex plugin remove`, which deletes the folder."""
    old = env.make_codex_plugin("roommates-alpha", "1.0.0", clis=("alpha-cli",))
    code, out, err = cli("link")
    assert code == 0, err
    assert "link  ~/.local/bin/alpha-cli -> roommates-alpha\n" in out  # not pinned: found again at run time
    shim = os.path.join(env.bin_dir, "alpha-cli")
    assert run_shim(env, "sh", shim, "x").stdout == "roommates-alpha 1.0.0 alpha-cli x\n"
    env.make_codex_plugin("roommates-alpha", "1.1.0", clis=("alpha-cli",))
    shutil.rmtree(old)
    assert run_shim(env, "sh", shim).stdout.startswith("roommates-alpha 1.1.0 ")
    shutil.rmtree(os.path.join(env.codex_plugins, "cache", "roommates", "roommates-alpha"))
    r = run_shim(env, "sh", shim)
    assert r.returncode == 127 and "roommates shim: roommates-alpha is not installed" in r.stderr


def test_shim_passes_stdin_and_exit_code(env, cli):
    path = env.make_plugin("roommates-alpha", "1.0.0")
    env.write_exe(os.path.join(path, "bin", "echo-in"), "#!/bin/sh\ncat\nexit 3\n")
    env.install("roommates-alpha", path)
    cli("link")
    r = run_shim(env, "sh", os.path.join(env.bin_dir, "echo-in"), stdin="hello\n")
    assert (r.returncode, r.stdout) == (3, "hello\n")


def test_dry_run_writes_nothing(env, alpha, cli):
    code, out, _ = cli("link", "--dry-run")
    assert code == 0
    assert "would link  ~/.local/bin/alpha-cli" in out
    assert not os.path.exists(env.bin_dir)


def test_never_overwrites_a_foreign_file(env, alpha, cli):
    os.makedirs(env.bin_dir)
    mine = os.path.join(env.bin_dir, "alpha-cli")
    with open(mine, "w") as fh:
        fh.write("#!/bin/sh\necho my own script\n")
    code, out, err = cli("link")
    assert code == 1
    assert "~/.local/bin/alpha-cli: exists and isn't a roommates shim" in err
    with open(mine) as fh:
        assert fh.read() == "#!/bin/sh\necho my own script\n"
    assert os.path.exists(os.path.join(env.bin_dir, "alpha-two"))  # the rest still linked


def test_relink_is_idempotent_and_prunes_stale(env, alpha, cli):
    cli("link")
    code, out, _ = cli("link")
    assert code == 0 and "ok      alpha-cli -> roommates-alpha" in out
    os.unlink(os.path.join(alpha, "bin", "alpha-two"))
    code, out, _ = cli("link")
    assert "remove ~/.local/bin/alpha-two (roommates-alpha no longer provides alpha-two)" in out
    assert not os.path.exists(os.path.join(env.bin_dir, "alpha-two"))


def test_remove_only_removes_shims(env, alpha, cli):
    cli("link")
    other = os.path.join(env.bin_dir, "not-ours")
    with open(other, "w") as fh:
        fh.write("#!/bin/sh\n")
    code, out, _ = cli("link", "--remove", "--dry-run")
    assert "would remove ~/.local/bin/alpha-cli" in out and os.path.exists(os.path.join(env.bin_dir, "alpha-cli"))
    code, out, _ = cli("link", "--remove")
    assert code == 0
    assert sorted(os.listdir(env.bin_dir)) == ["not-ours"]
    code, out, _ = cli("link", "--remove")
    assert "no roommates shims in ~/.local/bin" in out


def test_renamed_copies_and_links_are_left_alone(env, alpha, cli):
    """A backup of a shim under another name used to be deleted as a stale shim by the next link."""
    cli("link")
    shim = os.path.join(env.bin_dir, "alpha-cli")
    backup = os.path.join(env.bin_dir, "alpha-cli.bak")
    shutil.copy(shim, backup)
    os.symlink(shim, os.path.join(env.bin_dir, "ac"))
    for args in (("link",), ("link", "--dry-run"), ("link", "--remove", "--dry-run")):
        code, out, _ = cli(*args)
        assert code == 0
        assert "leave   ~/.local/bin/alpha-cli.bak alone (a copy of the alpha-cli shim" in out
        assert "remove ~/.local/bin/alpha-cli.bak" not in out and "remove ~/.local/bin/ac" not in out
    assert os.path.exists(backup) and os.path.islink(os.path.join(env.bin_dir, "ac"))
    code, out, _ = cli("link", "--remove")
    assert code == 0 and os.path.exists(backup) and not os.path.exists(shim)


def test_bin_dir_option_and_config(env, alpha, cli, tmp_path):
    cli("link", "--bin-dir", str(tmp_path / "mybin"))
    assert os.path.exists(tmp_path / "mybin" / "alpha-cli")
    env.write_config('[general]\nbin_dir = "~/tools"\n')
    cli("link")
    assert os.path.exists(os.path.join(env.home, "tools", "alpha-cli"))
    env.write_config("[general]\nbin_dir = 3\n")
    code, _, err = cli("link")
    assert code == 1 and "bin_dir must be a path" in err


def test_name_clash_first_plugin_wins(env, cli):
    a = env.make_plugin("roommates-browser", "1.0.0", clis=("shared-cli",))
    b = env.make_plugin("roommates-zeta", "1.0.0", clis=("shared-cli",))
    env.install("roommates-browser", a)
    env.install("roommates-zeta", b)
    code, out, err = cli("link")
    assert code == 0
    assert "skip roommates-zeta/bin/shared-cli: roommates-browser already provides shared-cli" in err
    assert run_shim(env, "sh", os.path.join(env.bin_dir, "shared-cli")).stdout.startswith("roommates-browser ")


def test_plugin_dir_shims_are_pinned(env, cli, tmp_path):
    work = env.make_plugin("roommates-alpha", "dev", clis=("alpha-cli",), root=str(tmp_path / "work"))
    code, out, _ = cli("link", "--plugin-dir", work)
    assert "(pinned to" in out
    r = run_shim(env, "sh", os.path.join(env.bin_dir, "alpha-cli"))
    assert r.stdout.startswith("roommates-alpha dev ")
    shutil.rmtree(work)
    r = run_shim(env, "sh", os.path.join(env.bin_dir, "alpha-cli"))
    assert r.returncode == 127 and "which is gone; run roommates link again" in r.stderr


def test_shim_text_is_marked_and_shellcheck_clean(env, alpha, cli):
    cli("link")
    shim = os.path.join(env.bin_dir, "alpha-cli")
    meta = core_shims.read_meta(shim)
    assert meta == {"plugin": "roommates-alpha", "market": "roommates", "cli": "alpha-cli", "pinned": ""}
    if not SHELLCHECK:
        pytest.skip("shellcheck not installed")
    r = subprocess.run([SHELLCHECK, "-s", "sh", shim], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout


def test_read_meta_rejects_other_files(tmp_path):
    p = tmp_path / "x"
    p.write_text('#!/bin/sh\n# roommates-shim {"plugin": "a"}\n')
    assert core_shims.read_meta(str(p)) is None  # no cli
    p.write_text("#!/bin/bash\n# roommates-shim {}\n")
    assert core_shims.read_meta(str(p)) is None
    assert core_shims.read_meta(str(tmp_path / "missing")) is None


def test_doctor_checks(env, alpha, cli):
    plugins = __import__("core_plugins").discover()
    assert core_shims.check(plugins, env.bin_dir)[0][0] == "ok"  # none linked is fine
    cli("link")
    levels = core_shims.check(plugins, env.bin_dir)
    assert levels == [("ok", "shims", "3 in ~/.local/bin, all resolve to a live install")]
    env.uninstall("roommates-alpha")
    got = core_shims.check(plugins, env.bin_dir)
    assert any(lv == "fail" and "alpha-cli (roommates-alpha is not installed" in d for lv, _, d in got)
    env.install("roommates-alpha", alpha)
    os.unlink(os.path.join(env.bin_dir, "alpha-two"))
    with open(os.path.join(env.bin_dir, "alpha-two"), "w") as fh:
        fh.write("mine")
    got = core_shims.check(plugins, env.bin_dir)
    assert ("warn", "shims", "not roommates shims, left alone: ~/.local/bin/alpha-two") in got
    assert core_shims.on_path(env.bin_dir, f"/usr/bin:{env.bin_dir}/")
