# Prompt lint (`roommates-prompt-lint`)

Every Claude Code session starts by reading a pile of text: your CLAUDE.md, the project's
CLAUDE.md files, rules, the memory index, and the description of every skill it can use. That
text goes out again on every turn. Nobody sees the total, and it only grows: each correction
becomes one more line in a CLAUDE.md, each new skill one more description.

This plugin measures it:

- **`prompt-budget`**: finds everything a session in a given project loads at start, measures
  each piece against a budget, runs a few cheap lint rules, and exits 1 when something is over.
  No model calls; it reads files and counts bytes.
- **`prompt-lint`**, a skill: when to run `prompt-budget`, how to read it, and how to cut.

## Install and configure

```
/plugin install roommates-prompt-lint@roommates
prompt-budget                       # inside a session the plugin's bin/ is on PATH
python3 <plugin dir>/doctor.py      # or `roommates doctor`
```

Every setting is optional and lives under `[prompt_lint]` in `~/.config/roommates/config.toml`;
[`config.example.toml`](../../plugins/roommates-prompt-lint/config.example.toml) lists them all with
their defaults. `doctor.py` checks the Python version and the config section, then measures the
current directory and warns, with the count, when something is over budget.

## Why it matters

A session pays for every always-loaded byte on every turn, before you have typed anything.
Prompt caching makes the repeats cheaper, but the text still takes room in the context window and
competes for the model's attention with the task at hand.

- A 30 KB CLAUDE.md is about 7,500 tokens (at the usual estimate of 4 bytes a token), in every
  session, on every turn.
- Skill descriptions are listed in every session, even when the skill never runs. Claude Code
  gives the whole listing about 1% of the context window; past that it drops descriptions,
  starting with the skills you use least, and a skill with no description is rarely picked
  unprompted.
- An `@path` import doesn't make a file cheaper. The imported file loads with the one that
  imports it.

## What it reads

For a project directory (default: the current one), in the order Claude Code loads them:

| What | Where | Loads |
|---|---|---|
| Managed policy CLAUDE.md | `/etc/claude-code/CLAUDE.md`, or `/Library/Application Support/ClaudeCode/CLAUDE.md` on macOS | every session |
| User CLAUDE.md | `~/.claude/CLAUDE.md` (`$CLAUDE_CONFIG_DIR` moves `~/.claude`) | every session |
| User rules | `~/.claude/rules/**/*.md` | every session |
| Project files | `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md` in the project directory and every directory above it up to, not including, `/`, outermost first; a project under `$HOME` meets `~/.claude` on the way up, and that is the user layer above, counted once | every session in this project |
| Project rules | `.claude/rules/**/*.md` next to those files | every session; a rule with `paths:` only when Claude touches a matching file |
| AGENTS.md | `AGENTS.md`, `.claude/AGENTS.md` up the tree, only when none of the project files above exist | every session in this project |
| Imports | `@path` in any of the CLAUDE.md or AGENTS.md files, up to 4 hops, relative to the importing file; not inside code spans or fenced code | with the file that imports them |
| Memory index | `~/.claude/projects/<slug>/memory/MEMORY.md` | every session in this project (the first 200 lines or 25 KB) |
| Skill listing | `name` + `description` (+ `when_to_use`) of `~/.claude/skills/*/SKILL.md`, project `.claude/skills/*/SKILL.md` from the project directory up to the repo root, and the skills of enabled plugins | every session; the body only when the skill is invoked |

Details that matter for the numbers:

- `<slug>` is the main checkout's absolute path with every character that isn't a letter or digit
  replaced by `-` (`/home/me/code/my.app` becomes `-home-me-code-my-app`). Worktrees and
  subdirectories of one repo share it. Outside git, the directory itself is used.
  `autoMemoryDirectory`, `autoMemoryEnabled`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY` and
  `CLAUDE_CODE_PROJECT_DIR_NAME` are honoured.
- Block-level HTML comments (`<!-- ... -->` on their own lines) are stripped before Claude Code
  loads a file, so they aren't counted.
- A skill with `disable-model-invocation: true` isn't in the listing and costs nothing there.
  A skill without a description is listed with its body's first paragraph.
- Enabled plugins come from `enabledPlugins` in `~/.claude/settings.json` and the project's
  `.claude/settings.json` and `.claude/settings.local.json`, looked up in
  `~/.claude/plugins/installed_plugins.json`. A project-scoped install counts only in its own
  project.

The sources are the Claude Code docs pages on
[memory](https://code.claude.com/docs/en/memory) and [skills](https://code.claude.com/docs/en/skills).

## Budgets and why

| Key | Default | Why |
|---|---|---|
| `user_max_bytes` | 10,240 (10 KB) | ~2,500 tokens. The Claude Code docs suggest under 200 lines per CLAUDE.md; 200 lines of rules at ~50 characters is about 10 KB. It loads in every project, so it gets the biggest share. |
| `project_max_bytes` | 8,192 per file | ~2,000 tokens. It stacks on top of the user file, and a monorepo stacks several. |
| `rule_max_bytes` | 4,096 per file | A rule file is one topic. Past 4 KB it is several topics, or a reference that belongs in a skill. |
| `memory_max_lines` / `memory_max_bytes` | 40 lines / 4,096 | The index should be one short line per topic file. Claude Code itself stops at 200 lines or 25 KB and drops the rest. |
| `description_max_chars` | 450 per skill | Room for what the skill does and two or three trigger phrases. Claude Code cuts each entry at 1,536 characters, but 450-character entries already fill an 8,000-character listing at 17 skills. |
| `skill_listing_max_chars` | 8,000 | 1% of a 200k-token context window, at ~4 characters a token. That is my estimate of Claude Code's own listing budget; raise it if you run a larger window. |
| `total_max_bytes` | 25,600 (25 KB) | ~6,400 tokens, about 3% of a 200k window, before you type. Files plus the skill listing. |
| `body_max_words` | 3,000 | A SKILL.md body loads only when invoked, so over budget is a warning, not a failure. Long bodies are usually reference tables that could live in a sibling file. |

These are starting points, not measurements. Set any of them in the config, or give one file its
own budget:

```toml
[[prompt_lint.files]]
path = "~/.claude/CLAUDE.md"     # ~, absolute, or relative to the project; globs work
max_bytes = 12288                # max_lines for MEMORY.md, max_chars for a skill description
```

## Example

From a synthetic setup (the fixture in `tests/prompt_lint/conftest.py`; a test checks this
block against the real output):

<!-- example-output -->
```text
$ prompt-budget
prompt-budget: ~/code/demo-app
Sizes in bytes (B), lines or characters (ch). Tokens are bytes / 4, an estimate.

Always loaded (every session started here, every turn)
  STATUS  SIZE      BUDGET    ~TOKENS  WHAT               PATH
  ok      9,424 B   10,240 B  2,356    user CLAUDE.md     ~/.claude/CLAUDE.md
  ok      71 B      4,096 B   17       user rule          ~/.claude/rules/shell.md
  ok      1,467 B   8,192 B   366      project CLAUDE.md  ~/code/demo-app/CLAUDE.md  (size includes its imports)
  info    1,277 B   -         319      import             ~/code/demo-app/docs/architecture.md
  ok      40 B      8,192 B   10       CLAUDE.local.md    ~/code/demo-app/CLAUDE.local.md
  over    45 lines  40 lines  566      auto-memory index  ~/.claude/projects/-home-me-code-demo-app/memory/MEMORY.md

On demand (when Claude touches a matching file)
  STATUS  SIZE  BUDGET   ~TOKENS  WHAT                   PATH
  ok      63 B  4,096 B  15       project rule (paths:)  ~/code/demo-app/.claude/rules/api.md

Skill listing (descriptions every session; a body loads only when invoked)
  STATUS  DESCRIPTION  BUDGET  BODY WORDS  SKILL   PATH
  ok      68 ch        450 ch  1 / 3,000   deploy  ~/.claude/skills/deploy/SKILL.md
  ok      32 ch        450 ch  1 / 3,000   notes   ~/.claude/skills/notes/SKILL.md
  ok      65 ch        450 ch  1 / 3,000   seed    ~/code/demo-app/.claude/skills/seed-db/SKILL.md

Totals
  always-loaded files  13,267 B           ~3,316 tokens
  skill listing        186 / 8,000 ch                    ok
  everything above     13,453 / 25,600 B  ~3,363 tokens  ok
  (on-demand files add up to 63 B when they load)

Findings
  warn  no-trigger  ~/.claude/skills/notes/SKILL.md
        the description of notes never says when to use it
        fix: add when to use it, e.g. 'Use when the user asks to ...'
  warn  skill-name  ~/code/demo-app/.claude/skills/seed-db/SKILL.md
        name: seed but the folder is seed-db
        fix: rename the folder or set `name:` to the folder name
  warn  long-line  ~/code/demo-app/docs/architecture.md:3
        line is 1,260 characters (limit 400)
        fix: split it into one rule per line, or move the detail into a skill or reference file
  warn  duplicate-line  ~/.claude/CLAUDE.md:153, ~/code/demo-app/CLAUDE.md:4
        "- Run only the tests for what you changed, never the whole suite."
        fix: keep the rule in one file and delete the other copies; both load every session
  warn  home-path  ~/code/demo-app/CLAUDE.md:5
        absolute home path /home/alex
        fix: use ~ or a path relative to the repo; other people's home directories differ

1 over budget, 5 warnings.
```

The memory index is over (45 lines against 40), so the exit code is 1. The five findings are
warnings; `--strict` makes them fail too. `--quiet` prints only the over-budget rows and the
findings, and nothing at all when everything is fine. `--json` prints the whole report.

## Rule: over budget

**The gotcha.** A CLAUDE.md grows one correction at a time. Nobody decides to spend 4,000 tokens
a turn on it; it just gets there, and every parallel session pays.

**What it does.** Each file, the memory index, each skill description, the skill listing and the
total are compared with their budgets. Anything over is `over` and the exit code is 1. A file
that imports others is measured with its imports.

**Fix.** Work down from the biggest file: delete rules the model already follows without being
told and anything that is history (dates, PR numbers, why a rule was added); keep each rule in
one place; move anything that matters for only one task into that skill's body, a rule with
`paths:`, or a reference file a skill reads on demand. Then shorten what's left.

## Rule: `duplicate-line`

**The gotcha.** The same rule in your user CLAUDE.md and a project CLAUDE.md is paid for twice,
and when one copy is edited later the two disagree. In the example, `Run only the tests for what
you changed, never the whole suite.` is in both.

**What it does.** Compares lines of 40 characters or more (`duplicate_min_chars`) across all
always-loaded files, ignoring list markers, case and spacing. Repeats inside one file aren't
flagged.

**Fix.** Keep it in one file. Off: `[prompt_lint.rules] duplicate-line = false`, or
`--skip duplicate-line` for one run (the same goes for every rule below).

## Rule: `long-line`

**The gotcha.** A 1,000-character line is a paragraph of reasoning, a pasted log or a table row
nobody reads. It's hard to edit and easy to duplicate.

**What it does.** Flags the first line over 400 characters (`long_line_chars`) in each
always-loaded file and says how many more there are.

**Fix.** One rule per line, or move the detail to a file loaded on demand. Off:
`long-line = false`.

## Rule: `home-path`

**The gotcha.** `Fixtures live in /home/alex/fixtures` in a committed CLAUDE.md works for one
person and sends everyone else's agent to a folder that doesn't exist.

**What it does.** Looks for `/home/<name>`, `/Users/<name>` and `C:\Users\<name>` in files the
project shares: CLAUDE.md, `.claude/CLAUDE.md`, AGENTS.md, project rules, project skills and
their imports. Your own files (user CLAUDE.md, CLAUDE.local.md) are yours to fill with your own
paths. Placeholders like `/home/user` are ignored.

**Fix.** Use `~` or a path relative to the repo. Off: `home-path = false`.

## Rule: `skill-name`

**The gotcha.** A skill in `skills/seed-db/` with `name: seed` is invoked under one name and lives
on disk under another, and the next person looking for it greps the wrong word.

**What it does.** Compares the frontmatter `name` with the folder name for your skills and the
project's. Plugin skills aren't linted: they aren't yours to edit.

**Fix.** Rename one of them. Off: `skill-name = false`.

## Rule: `no-trigger`

**The gotcha.** `Keeps meeting notes in a folder.` says what a skill is, not when to reach for
it, so the model rarely picks it on its own.

**What it does.** Looks in a listed skill's description for a trigger: "Use when", "Use on",
"Run it after", "when the user" and similar. A skill with `when_to_use` passes.

**Fix.** Add one sentence: "Use when the user asks to ...". Off: `no-trigger = false`.

## Rule: `broken-import`

**The gotcha.** `@docs/architecture.md` in a CLAUDE.md after the file was renamed. Claude Code
skips a missing import without a word, so the instructions you think are loaded aren't.

**What it does.** Flags an `@path` that looks like a file (it has an extension) and doesn't
exist. `@types/node` and `@someone` in prose are left alone.

**Fix.** Correct the path or remove the import. Off: `broken-import = false`.

## Limits

- **Tokens are an estimate**: bytes / 4. Real counts depend on the tokenizer and the text; code
  and non-English text run higher.
- **Discovery follows Claude Code's docs as of December 2026** and will lag when they change.
  Not covered: `claudeMdExcludes`, `--add-dir` directories, the **Project instructions** setting
  that reads AGENTS.md alongside CLAUDE.md, `skillOverrides`, slash commands in
  `.claude/commands/`, plugins enabled only through managed settings or `--plugin-dir`, and the
  shortened folder name Claude Code may use for very long project paths. Whether `.claude/rules/`
  in a parent directory loads at start isn't spelled out in the docs; Claude Code's own walk
  includes it, and so does prompt-budget.
- **The skill listing total counts only what it can see.** Built-in and bundled skills share the
  same budget, so the real listing is bigger.
- Subdirectory CLAUDE.md files load when Claude works in that subdirectory; they aren't counted.
- The frontmatter reader handles what skills and rules use (plain, quoted and block strings,
  lists), not all of YAML.
- Tested on Linux and WSL2 (my machine), on Python 3.9 and 3.12. CI also runs the tests on macOS;
  the macOS managed policy path has not been checked on a real Mac.
