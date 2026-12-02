"""Budgets, per-path overrides, config validation and the lint rules."""

import os

import pytest


def test_default_budgets(env):
    env.write(env.path(".claude/CLAUDE.md"), "x" * 10240)
    assert env.scan(env.home)["items"][0]["status"] == "ok"
    env.write(env.path(".claude/CLAUDE.md"), "x" * 10241)
    rep = env.scan(env.home)
    assert rep["items"][0]["status"] == "over" and rep["over"] == 1
    assert rep["items"][0]["tokens"] == 10241 // 4


def test_project_and_rule_budgets(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(os.path.join(repo, "CLAUDE.md"), "x" * 8193)
    env.write(os.path.join(repo, ".claude/rules/r.md"), "x" * 4097)
    rep = env.scan(repo)
    assert [(it["kind"], it["status"], it["budget"]) for it in rep["items"]] == [("project", "over", 8192), ("project-rule", "over", 4096)]


def test_config_changes_budgets(env):
    env.write(env.path(".claude/CLAUDE.md"), "x" * 12000)
    rep = env.scan(env.home, "user_max_bytes = 12000\ntotal_max_bytes = 100\n")
    assert rep["items"][0]["status"] == "ok"
    assert rep["totals"]["total_status"] == "over" and rep["over"] == 1


def test_per_path_overrides(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(env.path(".claude/CLAUDE.md"), "x" * 11000)
    env.write(os.path.join(repo, ".claude/rules/big.md"), "x" * 5000)
    env.write(os.path.join(env.claude, "projects", env.pb.project_slug(repo), "memory", "MEMORY.md"), "- a\n" * 50)
    env.skill(env.path(".claude/skills/long"), "long", description="Use when needed. " + "z" * 500)
    cfg = (
        "[[prompt_lint.files]]\npath = '~/.claude/CLAUDE.md'\nmax_bytes = 11000\n"
        "[[prompt_lint.files]]\npath = '.claude/rules/*.md'\nmax_bytes = 6000\n"
        "[[prompt_lint.files]]\npath = '~/.claude/projects/*/memory/MEMORY.md'\nmax_lines = 60\n"
        "[[prompt_lint.files]]\npath = '~/.claude/skills/long/SKILL.md'\nmax_chars = 600\n"
    )
    rep = env.scan(repo, cfg)
    assert [(it["kind"], it["status"], it["budget"]) for it in rep["items"]] == [
        ("user", "ok", 11000),
        ("project-rule", "ok", 6000),
        ("memory", "ok", 60),
        ("skill", "ok", 600),
    ]


def test_memory_budget_lines_and_bytes(env):
    d = env.path("scratch")
    os.makedirs(d)
    mem = os.path.join(env.claude, "projects", env.pb.project_slug(d), "memory", "MEMORY.md")
    env.write(mem, "- a\n" * 41)
    assert env.scan(d)["items"][0]["status"] == "over"
    env.write(mem, "- " + "a" * 5000 + "\n")
    it = env.scan(d)["items"][0]
    assert it["size"] == 1 and it["status"] == "over" and "over the 4,096 B budget" in it["note"]


def test_skill_listing_total(env):
    for i in range(20):
        env.skill(env.path(f".claude/skills/s{i:02}"), f"s{i:02}", description="Use when asked. " + "w" * 400)
    rep = env.scan(env.home)
    assert all(it["status"] == "ok" for it in rep["items"])
    assert rep["totals"]["skill_listing_chars"] == 20 * (3 + 2 + 416)
    assert rep["totals"]["skill_listing_status"] == "over" and rep["over"] == 1


def test_body_words_warn_but_do_not_fail(env):
    env.skill(env.path(".claude/skills/big"), "big", body="word " * 3001)
    rep = env.scan(env.home)
    it = rep["items"][0]
    assert it["status"] == "warn" and "3,001 words" in it["note"] and rep["over"] == 0 and rep["warnings"] == 1


@pytest.mark.parametrize(
    "toml, msg",
    [
        ("nope = 1", "unknown key prompt_lint.nope"),
        ("user_max_bytes = 'big'", "user_max_bytes must be a whole number"),
        ("user_max_bytes = -1", "user_max_bytes must be a whole number"),
        ("user_max_bytes = true", "user_max_bytes must be a whole number"),
        ("managed_claude_md = 3", "managed_claude_md must be a string"),
        ("[prompt_lint.rules]\nnot-a-rule = false", "unknown rule prompt_lint.rules.not-a-rule"),
        ("[prompt_lint.rules]\nlong-line = 'off'", "long-line must be true or false"),
        ("[[prompt_lint.files]]\nmax_bytes = 1", "entry 1 needs path"),
        ("[[prompt_lint.files]]\npath = 'x'\nmax_words = 1", "unknown key max_words"),
        ("[[prompt_lint.files]]\npath = 'x'\nmax_bytes = 'a'", "max_bytes must be a whole number"),
    ],
)
def test_settings_errors(env, toml, msg):
    s, errors = env.pb.load_settings(env.pb.rc.parse_toml("[prompt_lint]\n" + toml))
    assert any(msg in e for e in errors), errors
    assert s["user_max_bytes"] == 10240  # defaults survive a bad value


def test_settings_section_not_a_table(env):
    s, errors = env.pb.load_settings({"prompt_lint": 3})
    assert errors == ["[prompt_lint] must be a table"] and s["rules"]["long-line"] is True
    _, errors = env.pb.load_settings({"prompt_lint": {"rules": [], "files": {}}})
    assert len(errors) == 2


# -- lint rules -------------------------------------------------------------------------------

DUP = "Run only the tests for what you changed, never the whole suite."


def test_duplicate_line(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(env.path(".claude/CLAUDE.md"), f"- {DUP}\nshort line\nshort line\n")
    env.write(os.path.join(repo, "CLAUDE.md"), f"1. {DUP.upper()}\nshort line\n")
    rep = env.scan(repo)
    assert env.rules_of(rep) == ["duplicate-line"]
    f = rep["findings"][0]
    assert f["where"] == "~/.claude/CLAUDE.md:1, ~/app/CLAUDE.md:1" and f["fix"]
    assert env.rules_of(env.scan(repo, "[prompt_lint.rules]\nduplicate-line = false\n")) == []


def test_duplicate_within_one_file_is_not_flagged(env):
    env.write(env.path(".claude/CLAUDE.md"), f"{DUP}\n{DUP}\n")
    assert env.scan(env.home)["findings"] == []


def test_duplicate_ignores_on_demand_files(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(os.path.join(repo, "CLAUDE.md"), f"{DUP}\n")
    env.write(os.path.join(repo, ".claude/rules/r.md"), f"---\npaths: src/**\n---\n{DUP}\n")
    assert env.scan(repo)["findings"] == []


def test_long_line(env):
    env.write(env.path(".claude/CLAUDE.md"), "ok\n" + "a" * 401 + "\n" + "b" * 500 + "\n")
    rep = env.scan(env.home)
    assert env.rules_of(rep) == ["long-line"]
    assert rep["findings"][0]["where"] == "~/.claude/CLAUDE.md:2" and "(2 such lines)" in rep["findings"][0]["message"]
    assert env.scan(env.home, "long_line_chars = 600\n")["findings"] == []


def test_home_path_only_in_shared_files(env):
    repo = env.path("app")
    os.makedirs(os.path.join(repo, ".git"))
    env.write(env.path(".claude/CLAUDE.md"), "My notes live in /home/alex/notes.\n")
    env.write(os.path.join(repo, "CLAUDE.local.md"), "Mine: /Users/alex/x\n")
    env.write(os.path.join(repo, "CLAUDE.md"), "Fixtures: /home/alex/fixtures\nExample: /home/user/app\n~/home/alex is relative\n")
    env.write(os.path.join(repo, ".claude/rules/r.md"), "Logs: C:\\Users\\alex\\logs\n")
    env.skill(os.path.join(repo, ".claude/skills/s"), "s", body="Run /Users/alex/bin/tool\n")
    rep = env.scan(repo)
    assert sorted(f["where"] for f in rep["findings"]) == [
        "~/app/.claude/rules/r.md:1",
        "~/app/.claude/skills/s/SKILL.md:5",
        "~/app/CLAUDE.md:1",
    ]
    assert env.rules_of(env.scan(repo, "[prompt_lint.rules]\nhome-path = false\n")) == []


def test_skill_name_mismatch(env):
    env.skill(env.path(".claude/skills/folder"), "other")
    env.skill(env.path(".claude/skills/noname"), None)
    rep = env.scan(env.home)
    assert env.rules_of(rep) == ["skill-name"] and "folder is folder" in rep["findings"][0]["message"]


@pytest.mark.parametrize(
    "desc, flagged",
    [
        ("Deploys the app.", True),
        ("Deploy the app. Use when the user says ship it.", False),
        ("Use on /deploy or 'ship it'.", False),
        ("Run it after editing CLAUDE.md.", False),
        ("Invoke this whenever a test fails.", False),
        ("Helps when you need a deploy.", False),
        ("A tool for deploys. It is used. On Mondays it rests.", True),
    ],
)
def test_no_trigger(env, desc, flagged):
    env.skill(env.path(".claude/skills/x"), "x", description=desc)
    assert (env.rules_of(env.scan(env.home)) == ["no-trigger"]) is flagged


def test_no_trigger_skips_when_to_use_and_hidden(env):
    env.skill(env.path(".claude/skills/a"), "a", description="Deploys.", extra="when_to_use: on release day\n")
    env.skill(env.path(".claude/skills/b"), "b", description="Deploys.", extra="disable-model-invocation: true\n")
    assert env.scan(env.home)["findings"] == []


def test_broken_import(env):
    env.write(env.path(".claude/CLAUDE.md"), "@missing.md and @types/node and @someone\n")
    rep = env.scan(env.home)
    assert env.rules_of(rep) == ["broken-import"] and rep["findings"][0]["where"] == "~/.claude/CLAUDE.md:1"
    assert "~/.claude/missing.md" in rep["findings"][0]["message"]
