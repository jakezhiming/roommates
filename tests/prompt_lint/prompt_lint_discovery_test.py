"""What prompt-budget finds: CLAUDE.md files up the tree, rules, imports, memory, skills, plugins."""

import json
import os


def kinds(report):
    return [(it["kind"], it["path"]) for it in report["items"] if it["kind"] != "skill"]


def test_finds_user_parent_and_project_files_in_load_order(env):
    env.write(env.path(".claude/CLAUDE.md"), "user\n")
    env.write(env.path(".claude/rules/a.md"), "rule a\n")
    env.write(env.path(".claude/rules/deep/b.md"), "rule b\n")
    env.write(env.path("code/CLAUDE.md"), "parent\n")
    repo = env.path("code/app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(os.path.join(repo, "CLAUDE.md"), "project\n")
    env.write(os.path.join(repo, ".claude/CLAUDE.md"), "dot-claude\n")
    env.write(os.path.join(repo, "CLAUDE.local.md"), "local\n")
    env.write(os.path.join(repo, ".claude/rules/style.md"), "style\n")
    project = os.path.join(repo, "pkg")
    env.write(os.path.join(project, "CLAUDE.md"), "nested\n")
    env.write(os.path.join(repo, "other", "CLAUDE.md"), "sibling: loads on demand, not at start\n")

    rep = env.scan(project)
    assert kinds(rep) == [
        ("user", "~/.claude/CLAUDE.md"),
        ("user-rule", "~/.claude/rules/a.md"),
        ("user-rule", "~/.claude/rules/deep/b.md"),
        ("project", "~/code/CLAUDE.md"),
        ("project", "~/code/app/CLAUDE.md"),
        ("project", "~/code/app/.claude/CLAUDE.md"),
        ("local", "~/code/app/CLAUDE.local.md"),
        ("project-rule", "~/code/app/.claude/rules/style.md"),
        ("project", "~/code/app/pkg/CLAUDE.md"),
    ]
    assert all(it["always"] for it in rep["items"])
    assert rep["totals"]["always_loaded_bytes"] == sum(it["bytes"] for it in rep["items"])
    local = env.by_path(rep, "CLAUDE.local.md")
    assert local["shared"] is False and env.by_path(rep, "app/CLAUDE.md")["shared"] is True


def test_claude_config_dir_moves_user_files(env, monkeypatch):
    other = str(env.tmp / "alt-claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", other)
    env.write(env.path(".claude/CLAUDE.md"), "ignored now\n")
    env.write(os.path.join(other, "CLAUDE.md"), "from the config dir\n")
    rep = env.scan(env.home)
    user = [it for it in rep["items"] if it["kind"] == "user"]
    assert len(user) == 1 and user[0]["path"].endswith("alt-claude/CLAUDE.md")
    assert rep["claude_dir"].endswith("alt-claude")


def test_home_dot_claude_is_not_counted_twice(env):
    env.write(env.path(".claude/CLAUDE.md"), "user\n")
    rep = env.scan(env.home)  # the upward walk also meets ~/.claude/CLAUDE.md
    assert kinds(rep) == [("user", "~/.claude/CLAUDE.md")]


def test_project_under_home_counts_the_user_layer_once(env):
    env.write(env.path(".claude/CLAUDE.md"), "user\n")
    env.write(env.path(".claude/rules/a.md"), "rule a\n")
    repo = env.path("code/app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(os.path.join(repo, "CLAUDE.md"), "project\n")
    for project in (repo, env.path(".claude/plugins/cache/x/y/1.0.0")):  # also from inside ~/.claude
        os.makedirs(project, exist_ok=True)
        rep = env.scan(project)
        got = kinds(rep)
        assert got.count(("user", "~/.claude/CLAUDE.md")) == 1
        assert got.count(("user-rule", "~/.claude/rules/a.md")) == 1
        assert not [k for k, p in got if p.startswith("~/.claude/") and k not in ("user", "user-rule")]
        want = len("user\n") + len("rule a\n") + (len("project\n") if project == repo else 0)
        assert rep["totals"]["always_loaded_bytes"] == want


def test_the_file_system_root_is_not_walked(env):
    dirs = env.pb.instruction_dirs(env.path("code/app"))
    assert "/" not in dirs and dirs[-1] == env.path("code/app") and dirs[0] == "/" + dirs[-1].split("/")[1]


def test_managed_policy_file_counts_but_has_no_budget(env):
    env.write(env.managed, "x" * 50_000 + "\n")
    rep = env.scan(env.home)
    it = rep["items"][0]
    assert it["kind"] == "managed" and it["status"] == "info" and it["budget"] is None
    assert rep["totals"]["total_status"] == "over"  # still part of what every session pays for


def test_html_block_comments_are_not_counted(env):
    env.write(env.path(".claude/CLAUDE.md"), "keep\n<!-- a note\nfor humans -->\n<!-- one line -->\n```\n<!-- kept in code -->\n```\n")
    it = env.scan(env.home)["items"][0]
    assert it["bytes"] == len("keep\n```\n<!-- kept in code -->\n```\n")


def test_path_scoped_rules_load_on_demand(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(os.path.join(repo, ".claude/rules/api.md"), '---\npaths:\n  - "src/api/**"\n---\n' + "x" * 5000 + "\n")
    env.write(os.path.join(repo, ".claude/rules/all.md"), "---\ndescription: no paths here\n---\nalways\n")
    rep = env.scan(repo)
    api, always = env.by_path(rep, "api.md"), env.by_path(rep, "all.md")
    assert api["always"] is False and "on demand" in api["loads"] and api["status"] == "over"
    assert always["always"] is True
    assert rep["totals"]["always_loaded_bytes"] == always["bytes"]
    assert rep["totals"]["on_demand_bytes"] == api["bytes"]


def test_agents_md_only_without_claude_md(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(os.path.join(repo, "AGENTS.md"), "agents\n")
    env.write(env.path(".claude/CLAUDE.md"), "user files don't count for the AGENTS.md check\n")
    assert [it["kind"] for it in env.scan(repo)["items"]] == ["user", "agents"]
    env.write(os.path.join(repo, "CLAUDE.local.md"), "local\n")
    assert [it["kind"] for it in env.scan(repo)["items"]] == ["user", "local"]


# -- @imports ---------------------------------------------------------------------------------


def test_imports_relative_home_and_nested(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(
        os.path.join(repo, "CLAUDE.md"),
        "See @docs/a.md and @~/shared/b.md.\n"
        "Not these: `@docs/c.md`, mail me@example.com\n"
        "```\n@docs/c.md\n```\n"
        "Spaces: @Design\\ Docs/d.md\n",
    )
    env.write(os.path.join(repo, "docs/a.md"), "a imports @nested.md\n")
    env.write(os.path.join(repo, "docs/nested.md"), "nested\n")
    env.write(os.path.join(repo, "docs/c.md"), "never imported\n")
    env.write(os.path.join(repo, "Design Docs/d.md"), "d\n")
    env.write(env.path("shared/b.md"), "b\n")
    rep = env.scan(repo)
    imports = [it["path"] for it in rep["items"] if it["kind"] == "import"]
    assert imports == ["~/app/docs/a.md", "~/app/docs/nested.md", "~/shared/b.md", "~/app/Design Docs/d.md"]
    top = env.by_path(rep, "app/CLAUDE.md")
    own = top["bytes"]
    assert top["size"] == own + sum(it["bytes"] for it in rep["items"] if it["kind"] == "import")
    assert "includes its imports" in top["note"]
    assert rep["totals"]["always_loaded_bytes"] == sum(it["bytes"] for it in rep["items"])  # no double count
    assert all(it["status"] == "info" and it["imported_by"] for it in rep["items"] if it["kind"] == "import")


def test_import_budget_counts_the_imports(env):
    env.write(env.path(".claude/CLAUDE.md"), "small @big.md\n")
    env.write(env.path(".claude/big.md"), "x" * 11_000)
    rep = env.scan(env.home)
    assert env.by_path(rep, ".claude/CLAUDE.md")["status"] == "over"


def test_import_cycle_stops(env):
    env.write(env.path(".claude/CLAUDE.md"), "@a.md\n")
    env.write(env.path(".claude/a.md"), "@b.md\n")
    env.write(env.path(".claude/b.md"), "@a.md and @../.claude/CLAUDE.md\n")
    rep = env.scan(env.home)
    assert [it["path"] for it in rep["items"]] == ["~/.claude/CLAUDE.md", "~/.claude/a.md", "~/.claude/b.md"]
    assert "import cycle" in env.by_path(rep, "b.md")["note"]


def test_imports_stop_after_four_hops(env):
    env.write(env.path(".claude/CLAUDE.md"), "@h1.md\n")
    for i in range(1, 7):
        env.write(env.path(f".claude/h{i}.md"), f"@h{i + 1}.md\n")
    rep = env.scan(env.home)
    assert [it["path"] for it in rep["items"]][1:] == [f"~/.claude/h{i}.md" for i in range(1, 5)]
    assert "more than 4 import hops" in env.by_path(rep, "h4.md")["note"]


def test_import_trailing_punctuation_is_trimmed(env):
    env.write(env.path(".claude/CLAUDE.md"), "Read @notes.md.\n")
    env.write(env.path(".claude/notes.md"), "n\n")
    assert [it["kind"] for it in env.scan(env.home)["items"]] == ["user", "import"]


# -- memory -----------------------------------------------------------------------------------


def test_project_slug_matches_claude_code(env):
    # Same shape as the folder names Claude Code creates under ~/.claude/projects/.
    assert env.pb.project_slug("/home/me/my.app") == "-home-me-my-app"
    assert env.pb.project_slug("/srv/app/.claude/worktrees/fix-x") == "-srv-app--claude-worktrees-fix-x"
    assert env.pb.project_slug("/tmp/a b_c") == "-tmp-a-b-c"


def test_memory_index_for_repo_subdir_and_worktree(env):
    repo = env.path("code/my.app")
    os.makedirs(os.path.join(repo, ".git", "worktrees", "wt1"))
    env.write(os.path.join(repo, ".git", "worktrees", "wt1", "commondir"), "../..\n")
    wt = os.path.join(repo, ".claude", "worktrees", "wt1")
    env.write(os.path.join(wt, ".git"), f"gitdir: {repo}/.git/worktrees/wt1\n")
    mem = os.path.join(env.claude, "projects", env.pb.project_slug(repo), "memory", "MEMORY.md")
    env.write(mem, "- [a](a.md)\n- [b](b.md)\n")
    assert env.pb.project_slug(repo).endswith("-code-my-app")
    for where in (repo, os.path.join(repo, "src"), wt):
        os.makedirs(where, exist_ok=True)
        it = [i for i in env.scan(where)["items"] if i["kind"] == "memory"]
        assert len(it) == 1 and it[0]["size"] == 2 and it[0]["unit"] == "lines", where


def test_memory_outside_git_uses_the_directory(env):
    d = env.path("scratch")
    os.makedirs(d)
    env.write(os.path.join(env.claude, "projects", env.pb.project_slug(d), "memory", "MEMORY.md"), "x\n")
    assert [i["kind"] for i in env.scan(d)["items"]] == ["memory"]


def test_memory_settings_and_env(env, monkeypatch):
    d = env.path("scratch")
    os.makedirs(d)
    env.write(os.path.join(env.claude, "projects", env.pb.project_slug(d), "memory", "MEMORY.md"), "x\n")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "1")
    assert env.scan(d)["items"] == []
    monkeypatch.delenv("CLAUDE_CODE_DISABLE_AUTO_MEMORY")
    env.write(os.path.join(d, ".claude", "settings.json"), json.dumps({"autoMemoryEnabled": False}))
    assert env.scan(d)["items"] == []
    env.write(os.path.join(d, ".claude", "settings.json"), json.dumps({"autoMemoryDirectory": "~/my-memory"}))
    env.write(env.path("my-memory/MEMORY.md"), "a\nb\nc\n")
    assert env.scan(d)["items"][0]["path"] == "~/my-memory/MEMORY.md"
    os.remove(os.path.join(d, ".claude", "settings.json"))
    monkeypatch.setenv("CLAUDE_CODE_PROJECT_DIR_NAME", "shared-name")
    env.write(os.path.join(env.claude, "projects", "shared-name", "memory", "MEMORY.md"), "y\n")
    assert env.scan(d)["items"][0]["path"] == "~/.claude/projects/shared-name/memory/MEMORY.md"


def test_memory_load_cap(env):
    d = env.path("scratch")
    os.makedirs(d)
    env.write(os.path.join(env.claude, "projects", env.pb.project_slug(d), "memory", "MEMORY.md"), "line\n" * 250)
    it = env.scan(d)["items"][0]
    assert it["size"] == 250 and it["bytes"] == 200 * 5 and "first 200 lines load" in it["note"]
    assert it["status"] == "over"


# -- skills -----------------------------------------------------------------------------------


def skills(report):
    return {it["name"]: it for it in report["items"] if it["kind"] == "skill"}


def test_user_project_and_nested_skills(env):
    env.skill(env.path(".claude/skills/mine"), "mine")
    repo = env.path("code/app")
    os.makedirs(os.path.join(repo, ".git"))
    env.skill(os.path.join(repo, ".claude/skills/proj"), "proj")
    env.skill(os.path.join(repo, "pkg/.claude/skills/nested"), "nested")
    env.skill(env.path("code/.claude/skills/above-repo"), "above-repo")
    env.skill(os.path.join(repo, "other/.claude/skills/sibling"), "sibling")
    got = skills(env.scan(os.path.join(repo, "pkg")))
    assert sorted(got) == ["mine", "nested", "proj"]
    assert got["mine"]["what"] == "user skill" and got["proj"]["what"] == "project skill"
    assert got["proj"]["listing_chars"] == len("proj") + 2 + len("Does a thing. Use when the user asks for the thing.")


def test_skill_listing_fields(env):
    base = env.path(".claude/skills")
    env.skill(os.path.join(base, "hidden"), "hidden", extra="disable-model-invocation: true\n")
    env.skill(os.path.join(base, "wtu"), "wtu", description="Short.", extra="when_to_use: Use on release day.\n")
    env.skill(os.path.join(base, "nodesc"), "nodesc", description=None, body="# Title\n\nFirst paragraph\nwraps here.\n\nSecond.\n")
    env.skill(os.path.join(base, "huge"), "huge", description="y" * 2000)
    got = skills(env.scan(env.home))
    assert got["hidden"]["listed"] is False and got["hidden"]["listing_chars"] == 0 and got["hidden"]["status"] == "info"
    assert got["wtu"]["size"] == len("Short. Use on release day.")
    assert got["nodesc"]["size"] == len("First paragraph wraps here.") and "first paragraph" in got["nodesc"]["note"]
    assert got["huge"]["status"] == "over" and got["huge"]["listing_chars"] == len("huge") + 2 + 1536
    assert "cut to 1536" in got["huge"]["note"]


def test_enabled_plugin_skills(env):
    repo = env.path("code/app")
    os.makedirs(os.path.join(repo, ".git"))
    cache = str(env.tmp / "plugin-cache")

    def plugin(name, skills_field=None):
        root = os.path.join(cache, name)
        env.skill(os.path.join(root, "skills", "s1"), "s1")
        if skills_field:
            env.write(os.path.join(root, ".claude-plugin", "plugin.json"), json.dumps({"name": name, "skills": skills_field}))
            env.skill(os.path.join(root, "extra", "s2"), "s2")
        return root

    reg = {
        "version": 2,
        "plugins": {
            "alpha@market": [{"scope": "user", "installPath": plugin("alpha", ["./extra"])}],
            "beta@market": [{"scope": "project", "projectPath": env.path("elsewhere"), "installPath": plugin("beta")}],
            "gamma@market": [{"scope": "local", "projectPath": repo, "installPath": plugin("gamma")}],
            "delta@market": [{"scope": "user", "installPath": plugin("delta")}],
            "eps@market": {"scope": "user", "installPath": plugin("eps")},
        },
    }
    env.write(os.path.join(env.claude, "plugins", "installed_plugins.json"), json.dumps(reg))
    env.write(
        os.path.join(env.claude, "settings.json"),
        json.dumps({"enabledPlugins": {"alpha@market": True, "beta@market": True, "delta@market": True}}),
    )
    env.write(
        os.path.join(repo, ".claude", "settings.local.json"),
        json.dumps({"enabledPlugins": {"gamma@market": True, "delta@market": False, "eps@market": True, "ghost@market": True}}),
    )
    got = skills(env.scan(repo))
    assert sorted(got) == ["alpha:s1", "alpha:s2", "eps:s1", "gamma:s1"]
    assert got["alpha:s1"]["what"] == "plugin skill (alpha@market)"


def test_plugin_skills_are_not_linted(env):
    root = str(env.tmp / "p")
    env.skill(os.path.join(root, "skills", "s1"), "other-name", description="No trigger words at all.")
    env.write(
        os.path.join(env.claude, "plugins", "installed_plugins.json"),
        json.dumps({"plugins": {"p@m": [{"scope": "user", "installPath": root}]}}),
    )
    env.write(os.path.join(env.claude, "settings.json"), json.dumps({"enabledPlugins": {"p@m": True}}))
    rep = env.scan(env.home)
    assert [it["name"] for it in rep["items"]] == ["p:other-name"] and rep["findings"] == []


# -- frontmatter ------------------------------------------------------------------------------


def test_frontmatter_parser(env):
    text = (
        "---\n"
        "name: x\n"
        "description: >-\n  folded line one\n  line two\n\n  new para\n"
        "literal: |\n  keep\n  lines\n"
        "quoted: 'it''s here'\n"
        'dq: "say \\"hi\\""\n'
        "plain: one\n  continues\n"
        'paths:\n  - "src/**"\n  - lib/*.py\n'
        "inline: [a, 'b']\n"
        "flag: true\n"
        "---\nbody\n"
    )
    fm, body = env.pb.parse_frontmatter(text)
    assert fm == {
        "name": "x",
        "description": "folded line one line two\nnew para",
        "literal": "keep\nlines",
        "quoted": "it's here",
        "dq": 'say "hi"',
        "plain": "one continues",
        "paths": ["src/**", "lib/*.py"],
        "inline": ["a", "b"],
        "flag": "true",
    }
    assert body == "body\n"
    assert env.pb.parse_frontmatter("no frontmatter\n") == ({}, "no frontmatter\n")
    assert env.pb.parse_frontmatter("---\nunterminated: yes\n")[0] == {}
