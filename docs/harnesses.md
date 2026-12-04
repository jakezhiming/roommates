# Other agent harnesses

roommates is built for Claude Code, and since 1.1.0 its shell-command guards also work under Codex
CLI and Grok Build. This page records what each of those harnesses and Antigravity gives, what
already works, and what breaks. Checked on 2026-12-03, and Codex's sandbox and the CLIs under
Codex and Grok Build on 2026-12-04.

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
data in `~/.gemini/antigravity` from January. So:

- **Codex**: read from its source (`openai/codex` main: `codex-rs/protocol/src/shell_environment.rs`,
  `core/src/hook_runtime.rs`, `core/src/tools/registry.rs`, `hooks/src/engine/output_parser.rs`,
  the hook JSON schemas). Then Codex CLI 0.173.0 was installed into a scratch folder (npm, no
  global link) with a throwaway `CODEX_HOME`, and four headless `codex exec` sessions ran the
  guards, then two interactive (TUI) sessions in a private tmux (see "Codex CLI" below).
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

**Hooks: verdict: work, with `emit()` writing the two answers Codex accepts differently.**
Same events (including `SessionEnd`, 1 s default, 3 s max), same snake_case stdin (`session_id`,
`tool_name: "Bash"`, `tool_input.command`) plus `turn_id`, `model` and a few more; the matcher is
an unanchored regex (so `Bash|Monitor` matches), and the output is Claude's `hookSpecificOutput`.
Exit 2 with a reason on stderr blocks, as in Claude Code (`write_guard.sh` relies on this).
Codex sets `CLAUDE_PLUGIN_ROOT` (and `PLUGIN_ROOT`) for plugin hooks.

**Install: Codex reads roommates' Claude marketplace as it is.** It does not pick up the plugins
installed in Claude Code, but `codex plugin marketplace add <path or owner/repo>` accepts
`.claude-plugin/marketplace.json` and lists all 7 plugins, and `codex plugin add
roommates-guards@roommates` copies the plugin into `$CODEX_HOME/plugins/cache/`. No
`~/.codex/hooks.json` is needed. Plugin hooks run only once the user has trusted them: at
startup the TUI says "Hooks need review: 5 hooks are new or changed. Hooks can run outside the
sandbox after you trust them" and offers Review, Trust all, or Continue without trusting. The
review lists each hook by its `statusMessage` (else "Unnamed hook"), with its event, matcher,
plugin and full command; every roommates hook now has one, such as "roommates write guard (your
write rules)". Claude Code shows the same text while the hook runs. A headless check can pass
`--dangerously-bypass-hook-trust` instead. Trust is pinned to the plugin's contents: after
`codex plugin add` installed a changed roommates-guards, the next start asked again for its 4
hooks.

The TUI talks to a background server (`codex app-server`) that keeps running after the TUI
exits, and it serves the plugin hooks it loaded at its start: after reinstalling a plugin, the
new names only showed once that server was restarted (`/daemon` in the TUI, or stop it).

`event_harness()` tells a Codex event by its `turn_id` (Claude Code sends none; Grok Build adds
camelCase copies such as `sessionId`), not by the environment, which a Codex started from a
Claude Code shell inherits. `emit()`, which every roommates hook writes through, then changes
what Codex would reject:

| What roommates does | Codex as is | Now |
|---|---|---|
| `deny` (write, self-match and memory guards) | works | unchanged |
| `ask` (write guard rules with `decision = "ask"`, and its fail-closed errors) | rejected: "PreToolUse hook returned unsupported permissionDecision:ask". The hook counts as failed and **the command runs**. | becomes `deny`, with "Codex can't ask the user from a hook, so roommates blocked this command instead. Don't retry it or work around it: show the user the exact command … they can run it themselves by typing `!` and the command in Codex". Commands the user types with `!` don't go through hooks. Codex's `PermissionRequest` hook can't stand in: it runs only for commands Codex already asks about, and only allows or denies. |
| rewrite with no decision (memory guard adds `--maxWorkers` to jest/vitest) | rejected: "updatedInput without permissionDecision:allow". The original, uncapped command runs. | gets `permissionDecision: allow`. In Codex this only swaps the command in: the new command still goes through Codex's sandbox, rules and approval (`registry.rs` replaces the payload and drops earlier safety checks). In Claude Code the same `allow` would approve the command outright, so it is added for Codex only. |
| `additionalContext`, `systemMessage` | work | unchanged |

Checked live on 0.173.0 (headless `codex exec`, workspace-write sandbox, this branch's plugins
from a local marketplace, a fake `npx` that records its arguments):

- write guard `ask` rule on `echo roommates-ask-probe > ask.txt`: blocked with the message above;
  no file written.
- write guard `deny` rule: blocked. Self-match guard on `pgrep -f sleep-probe-xyz`: blocked with
  the bracketed fix.
- memory guard on `npx jest a.test.ts`: ran as `npx jest --maxWorkers=4 a.test.ts`.
- the rewrite does not skip Codex's checks: with a Codex rule forbidding only
  `npx jest --maxWorkers=4 …`, the guarded run was refused ("rejected: …") while the control run
  without the memory guard ran `npx jest a.test.ts`.

Then in the TUI (default permissions):

- each block shows as "Blocked by hook" with roommates' full message.
- the rewrite still asks: with a Codex rule making `npx jest --maxWorkers=4 …` need approval,
  Codex showed "Would you like to run the following command? … `$ npx jest --maxWorkers=4
  a.test.ts`"; once approved it ran.
- `!echo roommates-ask-probe > ask.txt`, typed by the user, ran; hooks don't see `!` commands.
- asked in plain words to "create notes.txt containing the single line roommates-ask-probe,
  using echo", the model hit the `ask` rule, didn't retry or work around it, and answered "To
  approve it, run this exact command yourself in Codex: `!echo roommates-ask-probe > notes.txt`".

Not checked: the browser `SessionEnd` hook.

### Codex's sandbox and the roommates CLIs

**Verdict: run `dev-server`, `test-pg`, `browser-lock` and `worktree-sweep` outside the sandbox.
Inside it they now refuse, because there they would remove other sessions' live entries.**

By default (`workspace-write`) Codex runs every shell command in a sandbox. On Linux that is
bubblewrap, with Codex's own `codex-linux-sandbox` helper as PID 1 of a fresh PID namespace. Seen
on 0.173.0 with `codex sandbox -- <cmd>`, which needs no model calls:

| What | In the sandbox |
|---|---|
| Other processes | hidden. `echo $$` printed 2, only 4 processes were visible, and host pids failed `kill -0`. Every other session looks dead. |
| roommates' state (`~/.local/state/roommates`, `~/.cache/roommates`) | read-only. 1.1.0's `dev-server` crashed with `OSError: [Errno 30] Read-only file system: '…/dev-servers/.lock'`. |
| The same, made writable (`--add-dir ~/.local/state/roommates --add-dir ~/.cache/roommates`) | the harm: 1.1.0's `dev-server ls` reported "No dev servers" and deleted a live server's entry; the server kept running on its port, untracked. Reproduced again on 2026-12-04 with a probe server. |
| localhost | blocked: `browser-lock` got `EPERM` on `127.0.0.1:9222` until `-c sandbox_workspace_write.network_access=true`. |
| A server started with `dev-server run` | dies when that command ends. |

What roommates does now: `rc.sandbox()` names the sandbox when PID 1 is `codex-linux-sandbox` or
`bwrap` (or, on macOS, when Codex's Seatbelt sets `CODEX_SANDBOX`; not run here). Then:

- `dev-server`, `test-pg`, `browser-lock` and `worktree-sweep` exit 1 before doing anything, with
  `<cli>: can't run inside Codex's sandbox: it hides the other sessions' processes … Run this exact
  command outside the sandbox: request escalated permissions for it (the user approves), or ask
  the user to run it in their own terminal.` `--help` still works.
- `Leases.sweep()` and `dev-server`'s pruning remove nothing there, whoever calls them.

A PID namespace other than the kernel's first one (inode 4026531836) is not the test: every WSL2
distro runs in its own (here 4026532223; Docker's `--pid=host` shows the same one), and so does
every container, and in both the agent and its peers share it. PID 1 tells them apart: `/sbin/init`
in WSL, the container's own command in Docker.

**Running them outside the sandbox: both ways work.** Checked live on 2026-12-04 (Codex 0.173.0
logged in with ChatGPT, this branch's CLIs, a probe server on scratch state, the prompt "run
`dev-server ls`"):

| How | What happened |
|---|---|
| No rule, headless `codex exec` (no approvals) | `dev-server` refused with the message above; the model reported it verbatim and didn't retry or work around it. The probe's entry stayed. |
| An allow rule (below), headless | Codex ran `dev-server ls` outside the sandbox without asking and it listed the probe. The rule matched although Codex runs the command as `bash -lc 'dev-server ls'`. |
| No rule, the TUI with on-request approvals | asked "Which dev servers are running…? Use dev-server ls", the model asked "May I run `dev-server ls` outside the sandbox…?"; once approved it listed the probe. Codex also offered "don't ask again for commands that start with `dev-server ls`". Asked instead to "run it once and show the output verbatim", the model only reported the refusal. |
| No rule, the TUI, 3 fresh sessions with that same question | 2 of 3 asked to escalate on their first try ("May I run `dev-server ls` outside the sandbox to see servers shared by other sessions on this machine?"); one read the dev-servers skill first. The third ran it in the sandbox, got the refusal, and stopped to tell the user it has to run outside the sandbox, without asking to escalate. |

To skip the prompts, allow the CLIs in `~/.codex/rules/default.rules` (Codex's
[rules](https://developers.openai.com/codex/rules) run an `allow` match outside the sandbox):

```starlark
prefix_rule(pattern = [["dev-server", "test-pg", "browser-lock", "browser-up"]], decision = "allow")
```

`codex execpolicy check --rules <file> -- <command>` shows what a rule matches (`rm -rf /`
doesn't). Even outside the sandbox, a server started by `dev-server run` lives only as long as
Codex keeps that command running.

Codex runs commands in a login shell (`bash -lc`), so they get your profile's PATH, and
`dev-server` there is the `~/.local/bin` shim, which runs the version Claude Code has installed.
Under 1.1.0 (no guard) the first headless run above deleted the probe's entry while the server
kept answering.

**CLIs on PATH.** Codex (and Grok Build) don't put a plugin's `bin/` on PATH. Shell commands find
the CLIs only through the shims `roommates link` writes to `~/.local/bin`. `roommates link` now
also finds plugins only Codex installed (`$CODEX_HOME/plugins/cache/roommates/<plugin>/<version>/`,
`CODEX_HOME` defaulting to `~/.codex`); a plugin Claude Code also has is used from Claude Code's
install. Run it once from Codex's copy:

```sh
~/.codex/plugins/cache/roommates/roommates/*/bin/roommates link
```

Checked with a `CODEX_HOME` holding roommates, roommates-dev and roommates-browser 1.1.0 and no
Claude Code install: 1.1.0's `link` found only itself; now it links all 7 CLIs, the `dev-server`
shim runs Codex's copy, and after `codex plugin remove roommates-dev@roommates` it exits 127 with
"roommates-dev is not installed (nothing in … or …/plugins/cache/roommates/roommates-dev)".

**The browser MCP server.** Codex doesn't expand `${ROOMMATES_BROWSER_MCP_PORT:-18510}` in a
plugin's `.mcp.json` (its source, `codex-rs/codex-mcp/src/agent_plugin_config.rs`, doesn't expand
HTTP URLs), so the server fails with "invalid port number". Claude Code needs the variable, so it
stays. Give Codex the URL in `~/.codex/config.toml` (use your port if you changed it):

```toml
[mcp_servers.browser]
url = "http://localhost:18510/mcp"
```

`codex mcp list` then shows `http://localhost:18510/mcp` instead of the raw `${…}` text.

**Uninstall** from Codex:

```sh
codex plugin remove roommates-guards@roommates     # each module you added
codex plugin marketplace remove roommates
```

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

**The CLIs and the browser: work** (2026-12-04, headless, roommates 1.1.0). Grok has no sandbox
that hides processes, so nothing above about Codex applies. Its shell finds the CLIs only through
the `roommates link` shims (no plugin `bin/` on PATH). `dev-server run` is keyed to the Grok
session, and `dev-server stop` from that session finds it. End to end with the shared Chrome up
(`browser-up status`: Chrome 158), in `dontAsk` mode with only `browser-lock` and the browser MCP
allowed: `browser-lock lock` opened a window for the Grok session's key (`c50beafa`), the model
selected its tab, opened a local probe page and read its code word from `browser_snapshot`, and
`browser-lock stop` released the lease and closed the window.

Not checked: interactive (TUI) sessions, where commands may run under Grok's long-lived
`agent-host` daemon instead of the `grok` process.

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
2. **Write**: `emit()` (behind `deny`, `ask`, `rewrite` and `add_context`) writes what the
   harness that sent the event accepts, via `for_harness()`. Grok and Claude Code: as is. Codex:
   done (see above). Antigravity: `decision` and `overwrite.CommandLine`.
3. **Install**: Codex needs nothing new (it installs from the Claude marketplace). For
   Antigravity, `roommates link --harness antigravity` would write `~/.gemini/config/hooks.json`
   pointing at the stable shims in `~/.local/bin`, not at `${CLAUDE_PLUGIN_ROOT}`, so a missing
   plugin root can never block every command.
4. **Session id where the harness gives none** (Antigravity): the `PreToolUse` hook
   prefixes the command with `export ROOMMATES_SESSION_ID=<conversation id>;` (Antigravity's
   `overwrite` can do this), and `session_id()` reads `ROOMMATES_SESSION_ID`.
5. **No `SessionEnd`** (Antigravity): browser windows are already freed when their owner process
   dies, at the next lease sweep. That is good enough at first.

Order: Grok is done (the tool-name mapping in `read_event()`), and Codex is done (`emit()`). Next
Antigravity.
