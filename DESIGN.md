# roommates: design

House rules for running many Claude Code sessions on one machine.

This file is the design record: what was decided, why, and the risks and how they were settled.
The README says what roommates is for; this says how it is put together.

## The problem

Five to ten Claude Code sessions on one laptop fight over the same things:

| Shared thing | What goes wrong without a rule |
|---|---|
| The browser | Two sessions drive the same tab. A session's actions land on the tab the human is reading. The human clicks into a window an agent is driving and breaks its run. |
| Dev-server ports | Session B starts `npm run dev` on 3000, finds it taken, and either fails or silently tests session A's branch. |
| The database | Tests from two sessions write into one local database. A session points a "dry run" at a real database. |
| RAM | Three sessions start a test run at once; jest spawns one worker per core in each; the machine swaps, then the OOM killer takes something you cared about. |
| Worktrees | Sessions leave worktrees behind; disks fill; nobody knows which ones are safe to delete. |
| Context | A session runs for hours, its context grows past what is useful, and the next task inherits all of it. |
| The shell itself | `pgrep -f job.py` inside `bash -c '... pgrep -f job.py ...'` matches its own shell, so a wait loop never ends. |

Each rule in roommates exists because one of these happened. The module pages in
`docs/modules/` give the concrete case for each rule.

## Packaging

One git repo is a Claude Code **marketplace** holding several **plugins**, so people install only
the parts they want. Hooks change how every session behaves, so they are never bundled with the
browser or the CLIs someone might want on their own.

| Plugin | What it holds | Invasive? |
|---|---|---|
| `roommates` | `/roommates:setup` skill, `roommates` CLI (`doctor`, `config`, `link`, `services`), the shared library | no |
| `roommates-browser` | shared Playwright MCP launcher (`browser-mcp`), Chrome launcher (`browser-up`), `browser-lock` CLI, in-page overlay (lock, pill, action cursor), the `browser` skill, a `SessionEnd` hook that frees the session's window | adds an MCP server and a `SessionEnd` hook |
| `roommates-guards` | hooks: self-match guard, helper-model nudge, write guard, context nudge | hooks on every Bash, Monitor and Agent call and every prompt |
| `roommates-memory` | hook: heavy-command guard; CLIs: `mem-watch`, `stop-idle-sessions`; earlyoom template | hook on every Bash and Monitor call; optional user timers |
| `roommates-dev` | CLIs: `dev-server`, `test-pg`, `pg-mcp`; the shared Postgres MCP launcher; the `dev-servers` skill | no hooks |
| `roommates-sessions` | CLIs: `session-digest`, `worktree-sweep`, `worktree-move`, `handoff-save`; skills: `handoff`, `pickup`, `to-worktree`, `to-checkout` | optional user timer |
| `roommates-prompt-lint` | CLI: `prompt-budget`; skill: `prompt-lint` | no |

Repo layout:

```
.claude-plugin/marketplace.json     the marketplace: lists every plugin under plugins/
plugins/<name>/                     one folder per plugin (what Claude Code copies on install)
  .claude-plugin/plugin.json
  bin/                              CLIs (on the Bash tool's PATH while the plugin is enabled)
  hooks/hooks.json + hooks/*.py
  skills/<skill>/SKILL.md
  lib/roommates_common.py           vendored copy of common/ (see "Shared code")
  doctor.py                         this plugin's checks, run by `roommates doctor`
  config.example.toml               the plugin's config keys, commented, with their defaults
  services/*.json                   background jobs the core can install (see "Services")
  core/, browser/, mem/, mcp/       the plugin's own modules, when bin/ and hooks/ share code
common/roommates_common.py          the one source of truth for shared code
tests/<plugin>/                     tests (kept out of the installed plugin)
examples/demo-app/                  a small local web app used for demos, screenshots and e2e tests
bench/                              scripts that produce every number quoted in the docs
docs/modules/                       one page per module
docs/guide/                         a first parallel run, start to finish
scripts/                            repo tooling: check (everything CI runs), sync-common, check-links
scripts/record-demo/                records the README's GIF and the screenshots, in a container
```

Code shared by a plugin's CLIs and hooks lives in one folder per plugin rather than in `lib/`,
which stays a pure copy of `common/`: `core/` (the `roommates` CLI), `browser/` (the CDP
client, init page and overlay), `mem/` (the memory model the hook and `mem-watch` share) and
`mcp/` (the Postgres MCP launcher). The memory plugin also ships `system/` (the earlyoom
template).

### Shared code

Claude Code installs each plugin by copying its folder on its own, so plugins cannot import from
one another. The shared library lives once in `common/roommates_common.py`, and
`scripts/sync-common` copies it into each plugin's `lib/`. CI fails when a copy drifts.
It holds: config loading, platform detection, paths, notifications, session identity, a lease
helper, and hook I/O helpers (read the event, allow, deny, ask, rewrite, kill switch).
Session identity also covers other agent harnesses (Codex, Grok Build, Antigravity); what
each gives and lacks is in [docs/harnesses.md](docs/harnesses.md).

### Stable paths for things outside Claude Code

Plugins live in a versioned cache directory that changes on every update, so a systemd unit or a
launchd agent must never point into it. `roommates link` writes small shims into `~/.local/bin`
(configurable) that resolve the plugin's current install path from Claude Code's
`installed_plugins.json` at run time, falling back to the newest cached version. Services call the
shims. Inside a session the plugin's own `bin/` is already on PATH.

### Services

A plugin describes each background job in `services/*.json`, and only the core plugin turns them
into systemd user units (Linux, WSL) or launchd agents (macOS); no plugin installs its own.

```json
{"name": "roommates-pg-mcp", "description": "...", "command": ["pg-mcp", "serve", "{name}"],
 "kind": "daemon", "instances_from": "dev.databases", "platforms": ["linux", "wsl", "macos"]}
```

`kind` is `daemon` (kept running, restarted on failure) or `timer` (run every
`interval_seconds`). `command[0]` names a CLI in the plugin's `bin/`; the unit runs its shim in
`bin_dir`. `instances_from` names a config array of tables: the service runs once per entry,
with `{name}` in `command` replaced by the entry's name, as a systemd template
(`roommates-pg-mcp@app-dev.service`) or one launchd agent per entry
(`dev.roommates.pg-mcp.app-dev`). Any other key is rejected, so a setting the core doesn't apply
can't look as if it does. Nothing is installed unless the user names it
(`roommates services install mem-watch`, or `--all`).

## Config

One file, `~/.config/roommates/config.toml` (`$ROOMMATES_CONFIG` overrides the path,
`$XDG_CONFIG_HOME` is honoured). Every key is optional; a missing file means all defaults.
`/roommates:setup` writes a fully commented copy. Secrets (database URLs) never go in it: they go
in `~/.config/roommates/secrets.env` (mode 600), referenced by variable name.

Python is stdlib-only and must run on 3.9 (the `python3` macOS ships). `tomllib` arrived in 3.11,
so the library uses `tomllib` when present and otherwise a small parser for the subset the config
uses (tables, arrays of tables, strings, numbers, booleans, arrays). CI runs the parser against
`tomllib` on the same files.

```toml
[general]
notify = "auto"            # auto | notify-send | osascript | wsl-toast | none
bin_dir = "~/.local/bin"   # where `roommates link` puts shims

[browser]
cdp_port = 9222
mcp_port = 18510
chrome = ""                # auto-detect; WSL: Windows Chrome unless set
profile_dir = ""           # default: a dedicated profile under the data dir
action_cursor = true

[hooks]                    # every hook's on/off switch, by name
self-match-guard = true
agent-model-nudge = true
context-nudge = true
heavy-cmd-guard = true
browser-session-end = true # free the session's browser window when it ends
write-guard = false        # opt-in; rules below

[guards.agent_model]
cheap_model = "sonnet"
window_minutes = 30

[guards.context]
first_tokens = 250000
step_tokens = 100000

[[guards.write.rules]]
match = '\bgit\s+push\b.*\b(main|master)\b'
decision = "ask"
reason = "pushes to the default branch"

[memory]
floor_gb = "auto"          # auto: scaled to total RAM
jest_max_workers = 4
max_parallel = 4

[dev]
watch_ports = [3000, 5173, 8000, 8080]

[dev.test_pg]
image = "postgres:17-alpine"
port_min = 55400
port_max = 55499

[[dev.databases]]          # one shared Postgres MCP server per entry
name = "app-dev"
port = 18520
url_env = "APP_DEV_DATABASE_URL"   # looked up in secrets.env
access = "restricted"              # restricted (read-only) | unrestricted

[sessions]
worktree_roots = []        # e.g. ["~/code"]; empty: the sweep does nothing
sweep_min_age_minutes = 60

[prompt_lint]
description_max_chars = 450
```

Per-project settings (a migration command for `test-pg`, dev-server defaults) go in
`.roommates.toml` at the repo root, so they travel with the repo.

Each plugin lists every key it reads, commented and with its default, in its own
`config.example.toml`; `roommates config init` stitches them into one file and
`roommates config validate` checks a file against them. The block above is a sample, not the
full list. `worktree_roots` defaults to empty rather than `~/code`, so the sweep never touches a
folder you didn't name.

## Kill switches and failure modes

- Every hook reads its switch from `[hooks]` in the config and the env var `ROOMMATES_DISABLE`
  (comma-separated hook names, or `all`).
- Every hook **fails open**: any exception prints nothing and exits 0, and `hooks.json` appends
  `|| true`. A broken guard must never stop a session.
- The **write guard fails closed**: it is a tiny wrapper that runs the rules in a child process
  with a time budget. A crash, a syntax error in the rules or a timeout returns `ask`, and
  `hooks.json` runs it as `... || exit 2`, so even a broken wrapper blocks instead of letting the
  command through. It is off until the user adds rules.
- No hook ever answers `ask` except the write guard: an `ask` stalls an unattended session.
  Guards deny with a reason the agent can act on, or rewrite the command.

## Session identity and leases

Inside the Bash tool, Claude Code sets `CLAUDE_CODE_SESSION_ID` and `CLAUDE_PID`. Hooks get
`session_id` in their input. Every per-session resource (a browser window, a dev server, a test
database, a memory booking) is recorded as a **lease**: a small file under
`~/.local/state/roommates/<kind>/` naming the owner session, its pid and that pid's start time.
A lease is live while that exact process (pid plus start time, so pid reuse cannot fool it) is
running. Any command that takes a lease first sweeps dead ones, so a crashed session's window,
server or database is cleaned up by the next session that needs one. Writes use a lock file plus
write-to-temp-and-rename.

Only the browser has a `SessionEnd` hook (`browser-session-end`, which closes the session's
window on a clean exit); the other leases rely on the sweep. A dev server's lease belongs to the
server process rather than the session: if its runner is killed, the server stays up and stays
listed, until someone stops it (`dev-server stop --cwd` before removing a worktree). Test
databases are also removed after `max_age_hours`.

## Module designs

### Browser (`roommates-browser`) — the headline

What upstream already does (researched against the current `@playwright/mcp`, see "Prior art"):
an HTTP transport so one server can serve many clients, `--cdp-endpoint` to attach to a running
Chrome, `--init-script` / `--init-page`, `--caps devtools` (video, highlight, annotate, tracing)
and a built-in action overlay that pauses before every action. roommates does not rebuild any of
that. It adds the parts that only matter when **several sessions share one visible browser with a
human watching**:

1. **One shared server.** A launcher runs one pinned `@playwright/mcp` over HTTP on localhost for
   every session (systemd user unit or launchd agent), attached over CDP to a dedicated Chrome
   profile. The plugin's `.mcp.json` points sessions at it. Saves one Node process and one browser
   attach per session.
2. **A window per session, under a lease.** `browser-lock lock` opens a new window for the calling
   session (CDP `Target.createTarget` with `newWindow`), titles its first tab with a marker, and
   records the lease. Dead sessions' windows are closed by the next `lock`, and by the
   `SessionEnd` hook.
3. **A view-only lock with a pill.** The overlay is drawn inside the page rather than as a
   desktop window on top, so it works anywhere Chrome runs. The init page loads it into an isolated world of each page,
   where page scripts can't reach it, and it draws a thin frame and a draggable pill in a
   closed shadow root. While the session holds the lock, the page ignores the human's mouse,
   wheel and keys; the pill's "Take control" hands the window to the human, "Hand back" returns
   it. The page learns its own window's state through a binding the init page exposes from the MCP
   process, which maps the page to its window and the window to a lease. The hard part is letting
   Playwright's input through while blocking the human's, since both arrive as trusted events.
   An experiment settled it (see "Risks"): the init page wraps Playwright's input methods, and
   each wrapped call holds a short **pass** that lifts the shield on that page for the call's
   length; without the wrapper the lock is drawn but blocks nothing.
4. **Narration.** `browser-lock say "Checking the cart total"` shows the step under the session's
   title in its pill, so a human glancing at five windows sees what each is doing.
5. **An action cursor** that shows where the agent clicks: an orange arrow that glides to each
   point, a ring on each press, an outline on a field that gets filled. It draws only while the
   window is locked, and only input inside a pass, which is the agent's for sure. When the
   wrapper isn't loaded it falls back to timing (a real mouse sends a stream of moves
   milliseconds apart; automation sends one move and presses at the same point). It never delays
   an action.
6. **Driving rules** in the `browser` skill: lock and select your own tab before anything else;
   never select another session's tab; wait for a condition, never a fixed sleep; short action
   timeouts in code; one Playwright driver per session.
7. **A Chrome launcher** for Linux, macOS, and WSL2 (Windows Chrome, started through
   `powershell.exe`), with the flags that stop Chrome freezing covered or background windows.

The browser plugin needs Node 22 or newer: `browser-lock`'s CDP client uses Node's
built-in `WebSocket`, which Python's stdlib lacks and Node only ships from 22.

### Guards (`roommates-guards`)

- **self-match guard** (PreToolUse Bash, Monitor): denies `pgrep -f` / `pkill -f` whose pattern
  matches the command's own text, and suggests the bracket trick (`'[j]ob.py'`).
- **helper-model nudge** (PreToolUse Agent): a helper that would inherit the expensive model, and
  whose description reads as read-only work, is denied once with a request to set the cheaper
  model; the same call resent unchanged within the window passes. Words, model and window come
  from config.
- **write guard** (PreToolUse Bash, Monitor): fail-closed wrapper plus user rules (regex → ask or deny).
  Ships with commented examples, no hardcoded hosts.
- **context nudge** (UserPromptSubmit): past a context-size threshold, and every step after it,
  adds a reminder to offer a handoff when the new message starts a new phase.

### Memory (`roommates-memory`)

- **heavy-command guard** (PreToolUse Bash): adds `--maxWorkers` to uncapped jest/vitest runs,
  denies one command that fans out more than N interpreter processes, holds a heavy command
  (tests, typecheck, build, dev server) until RAM allows it, and books the memory it will use so
  two sessions cannot both spend the same free gigabytes. It never asks; after the wait it denies
  with the numbers.
- **mem-watch** (timer, every minute): warns under one threshold, stops idle sessions under a
  lower one, and terminates the biggest agent-started job when RAM is nearly gone. Notifications
  through `notify-send`, `osascript` or a WSL toast.
- **stop-idle-sessions**: stops idle Claude Code processes to give back memory; the chats stay
  resumable. It is also an optional timer (every 30 minutes).
- **earlyoom template** (Linux only, manual install, needs sudo): prefers killing build and test
  processes, avoids the session processes.
- Thresholds scale with total RAM unless set.

### Dev (`roommates-dev`)

- **dev-server**: `run NAME --port N --cwd DIR -- CMD` runs a server in its own process group with
  a log, refuses a taken port and names its owner; `ls` across sessions, `stop`, `stop --cwd`,
  `wait PORT`. Strips agent env vars from the child. Rewritten in Python for portability.
- **test-pg**: a throwaway Postgres per session on tmpfs in Docker or Podman, a port from a range,
  a memory cap, `--migrate "<cmd>"` or `[test_pg] migrate` in `.roommates.toml`, reaped after
  a max age.
- **pg-mcp**: one shared HTTP Postgres MCP server per configured database (wrapping the
  `postgres-mcp` project), read-only by default, URLs from `secrets.env`, localhost-only.

### Sessions (`roommates-sessions`)

- **session-digest**: a short, budgeted digest of another session from its transcript (last
  compaction summary, the turns after it without tool output, files edited, PRs, worktree state).
- **pickup** / **handoff** skills. Handoff writes the prompt to a file (`handoff-save`), prints
  it, and copies it to the clipboard where it can; the desktop app's task chip is used only when
  present.
- **worktree-sweep** (timer): removes agent worktrees that can no longer lose anything (clean,
  pushed, unused, quiet), never with `--force`.
- **to-worktree** / **to-checkout** skills: move uncommitted work between the main checkout and a
  worktree, through the `worktree-move` CLI.

### Prompt lint (`roommates-prompt-lint`)

- **prompt-budget**: measures what loads into every session (user and project `CLAUDE.md`,
  rules, memory index, every enabled skill's description) against budgets, and exits 1 when one is
  over. No model calls. The skill explains the budgets and how to cut.

## Platforms

| | Linux | macOS | WSL2 |
|---|---|---|---|
| Hooks, CLIs | CI + local | CI | local (author's machine) |
| Services | systemd user units | launchd agents | systemd user units (needs systemd in WSL) |
| Browser | Chrome/Chromium | Chrome | Windows Chrome via `powershell.exe`, or Linux Chrome under WSLg |
| Notifications | `notify-send` | `osascript` | Windows toast via `powershell.exe` |
| Memory numbers | `/proc/meminfo` | `vm_stat` + `sysctl` | `/proc/meminfo` |
| earlyoom | yes | n/a | yes |

What is tested where is listed honestly in the README; anything not run on a real machine says so.

## Prior art and what is new

Researched December 2026. roommates does not orchestrate agents or isolate them in containers. It
assumes they already share one host, and it settles the arguments over that host's resources.

| Project | What it does | Overlap with roommates |
|---|---|---|
| claude-squad, ccmanager, uzi | Terminal managers that run agents in tmux and worktrees | Start sessions; nothing for the browser, ports, databases or RAM. Complementary. |
| Crystal/Nimbalyst, emdash, vibe-kanban and similar | Desktop or kanban apps that run agents in worktrees and review their diffs | Same: orchestration and review, not runtime sharing. |
| container-use (Dagger) | A container and branch per agent | Strong isolation by replacing the host environment. roommates is for when you want agents on the real host, sharing one browser you can watch. |
| Claude Code agent teams, worktrees | Built-in task list, mailbox and worktree isolation | Files are isolated; runtime resources are not. |
| `@playwright/mcp` | HTTP transport, CDP attach, init scripts, devtools tools, per-client isolated contexts, an extension mode with a coloured tab group per session, a dashboard to take over a session's browser | The base roommates builds on. Missing for this use: a window per session in one shared visible browser, a lease that dies with the session, a lock so the human can't click into an agent's window by accident, a visible cursor that does not pace actions, and narration. |
| portless (Vercel Labs) | Stable named `.localhost` URLs for dev servers | Closest overlap with `dev-server`. roommates adds ownership: which session started what, refusal with the owner's name, stop by worktree. They can be used together. |
| Neon branching, PGlite | Per-branch or in-process Postgres | Building blocks. `test-pg` is the plain-Docker version for projects that already run Postgres migrations. |
| Hook collections (hookify, claude-code-hooks-mastery, claudekit) | General-purpose hook examples and safety hooks | No resource arbitration: nothing about memory, fan-out, or the self-matching `pgrep` trap. |

### Where roommates fits next to workflow stacks

pstack, superpowers, the official Anthropic plugins, wshobson/agents and similar collections shape
**how one agent thinks and works**: playbooks, principles, review loops, specialised agents. Some
include a worktree-per-task skill. None of them arbitrates what parallel sessions share at
runtime. roommates is the other half: it doesn't change how an agent reasons, it keeps ten of them
from colliding on one laptop. They stack: run pstack inside each session and roommates underneath.
The nearest peer found is agent-throttle (a machine-wide test semaphore and a worker-cap hook),
which overlaps with the memory module only.

### Why Playwright MCP and not Claude in Chrome

Claude in Chrome is Anthropic's extension that drives **your own, logged-in Chrome**. It is the
right tool for a quick look at a real site in your own session. roommates targets a different job,
agents testing an app under development while you watch, and that job needs things the extension
doesn't offer (checked against its docs and tool list, December 2026):

- **A dedicated, resettable profile**, away from your personal logins. The extension uses yours.
- **Many sessions at once.** Its docs promise a tab group per session, but the open issue
  [anthropics/claude-code#15193](https://github.com/anthropics/claude-code/issues/15193) reports
  sessions sharing one connection and navigating each other's tabs. roommates gives each session
  its own window under a lease that dies with the session.
- **Automation primitives**: device and viewport emulation, init scripts that survive reloads
  (the cursor and lock overlay are one), waiting on a specific network response, video and traces.
  The extension has a window resize, one-shot JavaScript and a 10-second wait.
- **Where it runs.** Its docs say it isn't supported in WSL, and it needs a visible, signed-in
  Chrome. Playwright runs on Linux, macOS, WSL2 (driving Windows Chrome over CDP) and headless CI.
- **Access to CDP**, which is what the per-session windows, lease cleanup and lock are built on.

The docs say this plainly and without knocking the extension: use it for browsing real sites as
yourself; use roommates-browser for agents testing your app.

What is new, in one line each: a shared visible browser with per-session windows, a human lock and
narration; memory booking across sessions so they can't spend the same free RAM twice; leases that
clean up after crashed sessions; and the budget check on what every session loads.

## Risks and how they were settled

1. **Blocking human input without blocking Playwright.** Both are trusted events. There were
   three options, and an experiment chose between them before the overlay was built: (a) CDP
   `Input.setIgnoreInputEvents` on the window's targets; (b) a page-level shield lifted for the
   length of each Playwright action, by wrapping Playwright's action methods in the init page;
   (c) timing-based filtering like the cursor's. The first probe (Playwright 1.65, headless
   Chromium) ruled out (a): with `Input.setIgnoreInputEvents` on, a Playwright `click` reports
   success but never reaches the page, and `press` is dropped too (only `fill`, which inserts
   text, got through), so it blocks the agent as well as the human. The overlay uses (b). (c)
   works only for the cursor: Playwright checks the hit target with `elementsFromPoint` before it
   sends any event, so timing can't lower the shield in time, and without the wrapper the lock is
   visual only rather than blocking the agent. The evidence is in `docs/modules/browser.md`.
2. **Plugin `bin/` on PATH** is documented for the Bash tool while a plugin is enabled, but
   `${CLAUDE_PLUGIN_ROOT}` is not exported there and it changes on every update. `doctor` checks
   PATH and `link` is the fallback for anything outside a session (services, your own terminal).
3. **macOS** is covered by CI only; nobody has run the services on a real Mac.

## Decisions log

- Marketplace of seven plugins, not one: hooks are invasive and opt-in.
- TOML config with a stdlib fallback parser, because Python 3.9 has no `tomllib`.
- All CLIs in Python (stdlib), except where a shell one-liner is clearer; any bash is 3.2-safe.
- The write guard is opt-in and ships without rules that name any real host.
- Background jobs are data (`services/*.json`) rendered by the core, so one tested code path
  writes every unit; a spec key the core doesn't know is an error, not ignored.
- launchd labels are `dev.roommates.<service without its roommates- prefix>`, so a label never
  says roommates twice.
- The Postgres MCP service sets no OOM priority: systemd already runs user units at a higher
  OOM score adjustment than the one it would have set, and launchd has no equivalent.
