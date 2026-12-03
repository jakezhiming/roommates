# Other agent harnesses

roommates is built for Claude Code. This page records what it would take to run its plugins
under Codex CLI, Grok Build and Antigravity: what each harness gives, what already works, and
what breaks. Checked on 2026-12-03.

## What roommates needs from a harness

| Need | Used by | Claude Code gives |
|---|---|---|
| A session id in the agent's shell commands | browser window per session, `dev-server` and `test-pg` ownership, leases | `$CLAUDE_CODE_SESSION_ID` |
| The session's owner process, to tell a live session from a dead one | lease sweeps, browser window cleanup | the `claude` process and `~/.claude/sessions/<pid>.json` |
| A hook before each shell command that can block it, rewrite it, or add a note | memory guard, self-match guard, write guard | `PreToolUse` on `Bash` |
| A hook when the session ends | the browser frees the session's window | `SessionEnd` |
| Plugin packaging: hooks with `${CLAUDE_PLUGIN_ROOT}`, `bin/` on PATH, skills, `.mcp.json` | every plugin | yes |

The first two now live in one place, the "Session identity across agent harnesses" section of
`common/roommates_common.py`: `harness()`, `session_id()`, `event_session_id()`,
`session_pid()`, `session_alive()`, `current_session()`. Claude Code's answers are unchanged.

## What was checked, and how

Codex and Antigravity are not installed in this WSL machine (no `codex` or `agy` on PATH).
Codex's config folder exists on the Windows side (`C:\Users\…\.codex`), and Antigravity left
data in `~/.gemini/antigravity` from January, but there is no binary to run. So:

- **Codex**: read from its source (`openai/codex` main: `codex-rs/protocol/src/shell_environment.rs`,
  `core/src/hook_runtime.rs`, `hooks/src/engine/output_parser.rs`, the hook JSON schemas). Not run.
- **Grok Build**: installed (2.0.9) and run: five headless `grok -p` sessions on the free plan,
  with a probe hook recording each hook's input and environment. Interactive sessions not run.
- **Antigravity**: its docs only (antigravity.google/docs: hooks, plugins, skills). Not run.

## Codex CLI

**Identity: works.** Codex puts `CODEX_SESSION_ID` in every shell command's environment, and a
hook's `session_id` is that same id. Its ids are time-ordered UUIDs (v7): the first 8 characters
are the creation time and change only every ~65 seconds, so two sessions started a minute apart
would have shared the same roommates key, and so one browser window and one test database.
`session_key()` now uses the last 8 characters (random) for such ids. The owner process is the
nearest `codex` ancestor. Caveat: Codex's app-server (desktop app, IDE extension) holds many
threads in one process, so liveness there means "the app is up".

**Hooks: close to Claude Code, three gaps.** Same events (including `SessionEnd`, 1 s default,
3 s max), same snake_case stdin (`session_id`, `tool_name`, `tool_input.command`), the shell tool
is matched as `Bash`, the matcher is an unanchored regex (so `Bash|Monitor` matches), and the
output is Claude's `hookSpecificOutput` with `allow`/`deny`. The words are not Proceed/Block/Modify.
Codex sets `CLAUDE_PLUGIN_ROOT` for plugin hooks.

| What roommates does | Under Codex |
|---|---|
| `deny` (self-match guard, memory guard) | works |
| `ask` (write guard rules with `decision = "ask"`) | rejected: "PreToolUse hook returned unsupported permissionDecision:ask". The hook counts as failed and the command runs. |
| `rewrite` with no decision (memory guard caps jest workers, self-match guard fixes `pgrep -f`) | rejected: "updatedInput without permissionDecision:allow". The original command runs. Adding `allow` would also approve the command outright, which roommates avoids on purpose. |
| `additionalContext` | works |
| Plugin format | Codex has its own `.codex-plugin/plugin.json`. Whether it reads a Claude marketplace is not documented. Hooks need a trust review before they run. |

## Grok Build

**Verdict: works, with `read_event()` renaming Grok's shell tool to `Bash`.** Before that change
the three shell-command guards ran but did nothing (see the table).

Grok reads the plugins you installed in Claude Code directly: no marketplace step, no copy.
`grok inspect` lists all 7 roommates plugins (enabled and trusted), their 3 hook files, all 9
skills, and the `browser` MCP server at `localhost:18510` (the `${…:-18510}` default is
expanded). It also loads your global CLAUDE.md, rules, `~/.claude/settings.json` permissions and
hooks, and other Claude plugins.

| What | Under Grok |
|---|---|
| Session id in shell commands | **works.** `$GROK_SESSION_ID` is set, and `current_session()` returned harness `grok`, the id, key `7ff88dc4` and the `grok` process, even with this Claude session's variables inherited (the ancestor walk picked the nearer harness). |
| Hook stdin | Claude's snake_case fields (`session_id`, `tool_input.command`, `hook_event_name: "PreToolUse"`) plus camelCase copies. **But `tool_name` is `run_terminal_command`, not `Bash`.** |
| `${CLAUDE_PLUGIN_ROOT}` | **works.** Set to the plugin folder, as is `GROK_PLUGIN_ROOT`. |
| Matcher `Bash\|Monitor` | **works.** Grok maps it, and the guards run on every shell command. |
| Self-match, write and memory guards | **work now.** Each checks `tool_name in ("Bash", "Monitor")`; Grok sends `run_terminal_command`, so before the fix they exited quietly (with a block rule for `roommates-deny-probe`, `echo roommates-deny-probe` ran). `read_event()` now maps the name (`SHELL_TOOL_ALIASES`). Checked live with this branch's hooks via `--plugin-dir`: the write guard blocked `echo roommates-deny-probe`, the self-match guard blocked `pgrep -f sleep-probe-xyz`, and the memory guard's `--maxWorkers=4` reached Grok's permission check. |
| `deny` output | **works**: the command is blocked and the model gets roommates' reason. |
| `ask` output | **works** (seen through a test hook that did the same rename): it became Grok's approval prompt ("hook … asks: roommates write guard: …"). |
| `updatedInput` rewrite | **works**: Grok's permission check got `npx --no-install vitest run --maxWorkers=4`, and your permission rules still apply to the rewritten command. |
| Context nudge (`UserPromptSubmit`) | runs. What it does there is out of scope (it reads Claude transcripts). |
| Browser `SessionEnd` | runs at session end, with the right plugin root. |

Until a roommates release carries this change, the installed plugins (which Grok loads from
`~/.claude/plugins/marketplaces/roommates`) still have the quiet guards.

Not checked: interactive (TUI) sessions, where commands may run under Grok's long-lived
`agent-host` daemon instead of the `grok` process; a skill that calls a roommates CLI; the
browser MCP in use.

## Antigravity

**Not installed, so not run.** Docs say: hooks exist (`SessionStart`, `PreToolUse`, `PostToolUse`,
`PreInvocation`, `PostInvocation`, `Stop`), configured in `.agents/hooks.json`,
`~/.gemini/config/hooks.json` or a plugin's `hooks.json`. Everything differs from Claude Code in
shape:

- The shell tool is `run_command` and its command is in `toolCall.args.CommandLine`.
- Stdin is camelCase with `conversationId`, no `session_id`.
- Output: `decision` (`allow`, `deny`, `ask`, …), `reason`, and `overwrite` (merged into the
  tool's args) for a rewrite. No way to add context from `PreToolUse`.
- No `UserPromptSubmit` and no `SessionEnd`; `Stop` fires when a run ends, which is not the same.
- Plugins use their own `plugin.json`; skills go in `.agents/skills/`.
- No session id is documented in shell commands, so `session_id()` returns '' and every
  conversation shares the key `manual`. The owner process is `agy` or the app, which holds many
  conversations, so liveness means "the app is up".

## Proposed next step: hook translation

One adapter in `common/`, and the hook scripts stay as they are:

1. **Read**: `read_event()` turns each harness's stdin into the Claude shape the hooks already
   use (`session_id`, `tool_name: "Bash"`, `tool_input.command`), using `event_session_id()` and
   the event's shape (`toolCall` means Antigravity).
2. **Write**: `deny`, `ask`, `rewrite` and `add_context` emit what the running harness accepts
   (Grok accepts Claude's output as it is).
   Codex: `ask` becomes `deny` with "needs your approval: …", and `rewrite` becomes a `deny` that
   gives the fixed command, since `allow` would skip the user's approval. Antigravity: `decision`
   and `overwrite.CommandLine`.
3. **Install**: `roommates link --harness codex|antigravity` writes that harness's hook file
   (`~/.codex/hooks.json`, `~/.gemini/config/hooks.json`) pointing at the stable shims in
   `~/.local/bin`, not at `${CLAUDE_PLUGIN_ROOT}`, so a missing plugin root can never block every
   command.
4. **Session id where the harness gives none** (Antigravity): the `PreToolUse` hook
   prefixes the command with `export ROOMMATES_SESSION_ID=<conversation id>;` (Antigravity's
   `overwrite` can do this), and `session_id()` reads `ROOMMATES_SESSION_ID`.
5. **No `SessionEnd`** (Antigravity): browser windows are already freed when their owner process
   dies, at the next lease sweep. That is good enough at first.

Order: Grok is done (the tool-name mapping in `read_event()`). Next Codex (the `ask` and rewrite
gaps), then Antigravity.
