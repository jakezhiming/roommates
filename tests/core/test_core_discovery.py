"""Finding installed roommates plugins and resolving a plugin's current install folder."""

from __future__ import annotations

import json
import os

import core_plugins as cp
import pytest


def test_installed_json_picks_roommates_marketplace_only(env):
    a = env.make_plugin("roommates-alpha", "1.0.0", clis=("alpha-cli",))
    other_market = env.make_plugin("roommates-alpha", "9.0.0", market="someone-else")
    not_ours = env.make_plugin("widget", "1.0.0")
    env.install("roommates-alpha", a)
    env.install("roommates-alpha", other_market, market="someone-else")
    env.install("widget", not_ours)
    found = cp.from_installed_json()
    assert [(p.name, p.path, p.version, p.source) for p in found] == [("roommates-alpha", a, "1.0.0", "installed")]


def test_user_scope_wins_over_project_scope(env):
    user = env.make_plugin("roommates-alpha", "1.0.0")
    local = env.make_plugin("roommates-alpha", "2.0.0")
    env.install("roommates-alpha", local, scope="local", projectPath="/tmp/some-project", lastUpdated="2026-06-01T00:00:00Z")
    env.install("roommates-alpha", user, scope="user")
    assert cp.resolve("roommates-alpha") == (user, None)


def test_newest_entry_when_no_user_scope(env):
    old = env.make_plugin("roommates-alpha", "1.0.0")
    new = env.make_plugin("roommates-alpha", "2.0.0")
    env.install("roommates-alpha", old, scope="project", lastUpdated="2026-01-01T00:00:00Z")
    env.install("roommates-alpha", new, scope="local", lastUpdated="2026-03-01T00:00:00Z")
    assert cp.resolve("roommates-alpha")[0] == new


def test_missing_install_path_falls_back_to_newest_cache_version(env):
    """Mid-update, the recorded folder may be gone already: use the newest cached version."""
    env.make_plugin("roommates-alpha", "1.9.0")
    newest = env.make_plugin("roommates-alpha", "1.10.0")
    env.install("roommates-alpha", os.path.join(env.tmp, "gone", "1.0.0"))
    assert cp.resolve("roommates-alpha") == (newest, None)


def test_no_installed_json_scans_cache(env):
    env.make_plugin("roommates-alpha", "0.9.0")
    newest = env.make_plugin("roommates-alpha", "0.10.0")
    beta = env.make_plugin("roommates-beta", "abc1234", market="a-fork")
    env.make_plugin("unrelated", "1.0.0")
    assert cp.resolve("roommates-alpha") == (newest, None)
    found = {p.name: p for p in cp.from_cache()}
    assert set(found) == {"roommates-alpha", "roommates-beta"}
    assert found["roommates-alpha"].path == newest and found["roommates-beta"].path == beta
    assert found["roommates-beta"].market == "a-fork"
    assert cp.from_installed_json() is None


def test_uninstalled_plugin_has_a_clear_reason(env):
    a = env.make_plugin("roommates-alpha", "1.0.0")
    env.install("roommates-alpha", a)
    env.uninstall("roommates-alpha")
    path, why = cp.resolve("roommates-alpha")
    assert path is None
    assert "roommates-alpha is not installed" in why and "claude plugin install roommates-alpha@roommates" in why
    assert "roommates link --remove" in why


def test_nothing_anywhere(env):
    path, why = cp.resolve("roommates-alpha")
    assert path is None and "not installed" in why


def test_pinned_path(env, tmp_path):
    d = env.make_plugin("roommates-alpha", "dev", root=str(tmp_path / "checkout"))
    assert cp.resolve("roommates-alpha", "roommates", d) == (d, None)
    path, why = cp.resolve("roommates-alpha", "roommates", str(tmp_path / "removed"))
    assert path is None and "which is gone" in why


def test_claude_config_dir_is_honoured(env, tmp_path, monkeypatch):
    alt = tmp_path / "alt-claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(alt))
    d = env.make_plugin("roommates-alpha", "1.0.0", root=str(alt / "plugins" / "cache" / "roommates" / "roommates-alpha"))
    assert cp.resolve("roommates-alpha") == (d, None)


def test_garbage_installed_json_falls_back(env):
    d = env.make_plugin("roommates-alpha", "1.0.0")
    os.makedirs(env.plugins_root, exist_ok=True)
    with open(os.path.join(env.plugins_root, "installed_plugins.json"), "w") as fh:
        fh.write("{not json")
    assert cp.resolve("roommates-alpha") == (d, None)
    assert cp.from_installed_json() is None
    with open(os.path.join(env.plugins_root, "installed_plugins.json"), "w") as fh:
        json.dump({"plugins": {"roommates-alpha@roommates": {"installPath": d, "scope": "user"}}}, fh)  # one entry, not a list
    assert cp.resolve("roommates-alpha") == (d, None)


def test_discover_order_self_and_overrides(env, tmp_path):
    a = env.make_plugin("roommates-memory", "1.0.0")
    b = env.make_plugin("roommates-zeta", "1.0.0")
    c = env.make_plugin("roommates-browser", "1.0.0")
    for name, path in (("roommates-memory", a), ("roommates-zeta", b), ("roommates-browser", c)):
        env.install(name, path)
    names = [p.name for p in cp.discover()]
    assert names == ["roommates", "roommates-browser", "roommates-memory", "roommates-zeta"]
    core = cp.discover()[0]
    assert core.source == "self" and core.path == cp.SELF

    local = env.make_plugin("roommates-memory", "dev", root=str(tmp_path / "work"))
    got = {p.name: p for p in cp.discover([local])}
    assert got["roommates-memory"].path == local and got["roommates-memory"].pinned
    assert not got["roommates-browser"].pinned


def test_discover_plugin_dir_of_plugins(env, tmp_path):
    root = tmp_path / "repo" / "plugins"
    env.make_plugin("roommates-alpha", "x", root=str(root / "roommates-alpha"))
    # make_plugin puts the version as the last folder; a checkout has the plugin folder itself
    os.rename(root / "roommates-alpha" / "x", root / "alpha-tmp")
    os.rmdir(root / "roommates-alpha")
    os.rename(root / "alpha-tmp", root / "roommates-alpha")
    got = [p.name for p in cp.discover([str(root)], include_self=False)]
    assert got == ["roommates-alpha"]
    with pytest.raises(ValueError, match="no roommates plugin there"):
        cp.discover([str(tmp_path / "empty")])


def test_repo_checkout_is_detected():
    d = cp.checkout_plugins_dir()
    assert d is not None and os.path.isdir(os.path.join(d, "roommates"))
    names = [p.name for p in cp.discover(from_checkout=True, include_self=False)]
    assert names[0] == "roommates" and "roommates-guards" in names


def test_codex_only_plugin_is_found(env):
    """A plugin only Codex installed: found in Codex's cache, newest version, roommates marketplace only."""
    env.make_codex_plugin("roommates-alpha", "1.0.0")
    newest = env.make_codex_plugin("roommates-alpha", "1.10.0")
    env.make_codex_plugin("roommates-beta", "1.0.0", market="a-fork")
    os.makedirs(os.path.join(env.codex_plugins, "cache", "roommates", "roommates-alpha", "2.0.0"))  # no plugin.json: half-copied
    assert cp.resolve("roommates-alpha") == (newest, None)
    assert [(p.name, p.path, p.source) for p in cp.from_codex()] == [("roommates-alpha", newest, "codex")]
    got = {p.name: p for p in cp.discover()}
    assert got["roommates-alpha"].source == "codex" and not got["roommates-alpha"].pinned
    assert "roommates-beta" not in got


def test_codex_used_when_claude_lists_other_plugins(env):
    """installed_plugins.json exists (Claude has some roommates plugins) but not this one."""
    a = env.make_plugin("roommates-alpha", "1.0.0")
    env.install("roommates-alpha", a)
    b = env.make_codex_plugin("roommates-beta", "1.0.0")
    assert cp.resolve("roommates-beta") == (b, None)
    assert {p.name: p.path for p in cp.discover(include_self=False)} == {"roommates-alpha": a, "roommates-beta": b}


def test_claude_install_wins_over_codex(env):
    a = env.make_plugin("roommates-alpha", "1.0.0")
    env.install("roommates-alpha", a)
    env.make_codex_plugin("roommates-alpha", "9.0.0")
    assert cp.resolve("roommates-alpha") == (a, None)
    assert [p.path for p in cp.discover(include_self=False)] == [a]
    env.uninstall("roommates-alpha")  # removed from Claude Code: Codex's copy takes over
    assert cp.resolve("roommates-alpha")[0].endswith(os.path.join(".codex", "plugins", "cache", "roommates", "roommates-alpha", "9.0.0"))


def test_codex_home_is_honoured(env, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "alt-codex"))
    d = env.make_plugin(
        "roommates-alpha", "1.0.0", root=str(tmp_path / "alt-codex" / "plugins" / "cache" / "roommates" / "roommates-alpha")
    )
    env.make_codex_plugin("roommates-alpha", "2.0.0")  # under ~/.codex: not looked at
    assert cp.resolve("roommates-alpha") == (d, None)


def test_not_installed_anywhere_names_both_places(env):
    path, why = cp.resolve("roommates-alpha")
    assert path is None and os.path.join(".claude", "plugins", "cache") in why and os.path.join(".codex", "plugins", "cache") in why


def test_resolver_fits_in_single_quotes():
    assert "'" not in cp.RESOLVER_MAIN


def test_names():
    assert cp.full("browser") == "roommates-browser" and cp.full("roommates") == "roommates"
    assert cp.short("roommates-browser") == "browser"
    assert cp.is_roommates("roommates-x") and not cp.is_roommates("roommatesx")
