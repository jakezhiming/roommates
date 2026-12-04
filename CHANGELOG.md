# Changelog

All notable changes to roommates are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). A change to a config key or a CLI
flag is called out under **Changed**.

## [Unreleased]

## [1.2.0] - 2026-12-04

### Added

- core: `roommates link` also finds plugins installed only by Codex CLI
  (`$CODEX_HOME/plugins/cache/roommates/`, default `~/.codex`), and its shims follow Codex's
  updates. A plugin Claude Code also has is still used from Claude Code's install. Codex and Grok
  Build don't put a plugin's `bin/` on PATH, so these shims are how their shells find the CLIs.
- docs: Codex's sandbox limits, the `[mcp_servers.browser]` setting Codex needs (it doesn't expand
  `${ROOMMATES_BROWSER_MCP_PORT:-18510}` in `.mcp.json`), how to run the roommates CLIs outside
  the sandbox (an approval prompt, or a Codex rule; both checked live), and the Codex uninstall
  commands. See
  [docs/harnesses.md](docs/harnesses.md).
- dev: `test-pg` says when a test database outgrew its memory cap. The kernel then kills a
  postgres process, every open connection drops and the session sees "server closed the
  connection unexpectedly", which looks like a bug in its own code. `test-pg ls` shows how many
  times it happened per container (`oom_kills` in `--json`), and `test-pg dsn` and a `test-pg
  start` that reuses the container warn on stderr with the cap and how to raise it. A project can
  set its own cap with `[test_pg] memory` in `.roommates.toml`.
- memory: when an OOM kill happens inside a test-pg container, mem-watch's log line and
  notification name the container, so it reads as "this test database is too big for its cap",
  not "the machine ran out of memory".
- sessions: worktrees the sweep keeps because of uncommitted changes no longer sit there
  unnoticed. Each one's line says when that work was last touched, and past
  `[sessions] stale_dirty_days` (default 3; 0 turns it off) it is called stale and
  `roommates doctor` warns, naming each worktree with its dirty path count and age.
  roommates still never removes uncommitted work. The sweep log no longer repeats the same
  "keep … uncommitted changes" line every 30 minutes: a kept worktree is logged when it first
  shows up and when its reason changes; removals and errors are still logged every run.

### Changed

- dev: `test-pg` starts Postgres with `max_wal_size=128MB` (and `min_wal_size=32MB`). The WAL
  sits in the same RAM-backed data directory as the data, and Postgres' default let it grow to
  about the size of the data, so a 1 GB container was killed at about 0.85 GB of test data; it
  now holds about twice that. New containers only: `test-pg stop` and start again.
- browser: `roommates doctor` no longer warns just because the dedicated Chrome isn't running.
  That is the normal state between uses (the browser skill runs `browser-up` when a session needs
  it), so a healthy machine always showed one warning. It still warns when there is no Chrome to
  start.
- memory: `stop-idle-sessions` no longer stops the same chat over and over when the Claude
  desktop app reopens it. The app restarts the process of a chat open in a tab or split, often
  minutes after it was stopped, so each stop freed its memory only until the restart. A session
  it stopped before that came back with no new message is now kept, with one log line saying to
  close it in the app and how much memory that frees; `--dry-run` shows the same reason. Under
  memory pressure (`--pressure-gb`, mem-watch) it is still stopped. Stops are remembered for 7
  days in `~/.local/state/roommates/memory/stopped-sessions.json`.

### Fixed

- common, dev, browser, sessions: inside Codex's sandbox, which hides every other process,
  roommates no longer removes other sessions' leases and dev-server entries as dead (a Codex
  `dev-server ls` deleted a live Grok session's server entry, leaving its port held by an
  untracked server). `dev-server`, `test-pg`, `browser-lock` and `worktree-sweep` now exit 1 there
  with "can't run inside Codex's sandbox … Run this exact command outside the sandbox" instead of
  acting, or crashing on the read-only state folder. The test is the sandbox's PID 1
  (`codex-linux-sandbox` or `bwrap`), or `CODEX_SANDBOX` on macOS, not the PID namespace alone:
  WSL2 distros and containers have their own namespace too, and roommates works there.

## [1.1.0] - 2026-12-03

### Added

- common: session identity for other agent harnesses. `session_id()`, `session_pid()` and the new
  `harness()`, `session_alive()`, `event_session_id()` and `current_session()` answer for Codex
  (`$CODEX_SESSION_ID`) and Grok Build (`$GROK_SESSION_ID`) as well as Claude Code, whose answers
  are unchanged. See [docs/harnesses.md](docs/harnesses.md).
- guards, memory: the shell-command guards work under Grok Build, which reads Claude Code plugins
  directly. Its hook events name the shell tool `run_terminal_command`, which every guard used to
  skip; `read_event()` now reports it as `Bash`.
- guards, memory: the shell-command guards work under Codex CLI (checked on 0.173.0), which
  installs roommates from its Claude marketplace (`codex plugin marketplace add`). Codex rejected
  two of their answers and then ran the command anyway: a write-guard `ask` rule now blocks the
  command and tells the model to hand it to the user, who can run it with `!` (a Codex hook
  can't ask), and the memory
  guard's `--maxWorkers` rewrite now carries the `allow` Codex needs (there it only swaps the
  command in; Codex still checks the new command). Claude Code and Grok Build output is unchanged.
- guards, memory, browser: every hook has a `statusMessage`, such as "roommates write guard (your
  write rules)". Codex's hook trust review lists hooks by it (they showed as "Unnamed hook"), and
  Claude Code shows it while the hook runs.

### Changed

- guards: the self-match guard's message no longer says Claude Code runs the command; it says
  "your shell tool", and names `run_in_background` as Claude Code's.

### Fixed

- common: two Codex sessions started within about a minute of each other no longer share one
  session key (and so one browser window and one test database). Codex ids are time-ordered UUIDs
  whose first 8 characters are the creation time; those ids now key on their last 8 characters.

## [1.0.1] - 2026-12-03

### Fixed

- guards: the agent-model nudge names the model once. It read "If it really needs the session's
  model (claude-...) (it writes code, …)", with two brackets in a row.
- dev: `test-pg` works with Postgres 18 images (`postgres:18`, `pgvector/pgvector:pg18`). It
  mounted tmpfs on `/var/lib/postgresql/data` as well, which 18+ images refuse to start with; it
  now puts tmpfs where the image declares its data volume. A container that exits while starting
  now says so instead of "did not become ready within 60s".
- browser: `.mcp.json` sets a 2-minute call timeout, so a call whose setup hangs on a tab is
  given up instead of holding the session's later calls.

### Changed

- sessions: `pickup` ends an idle old session's process before stopping anything it started
  (while it lives, each of its finished background jobs wakes it for a full-price turn), and
  renames the new session "<old title> (cont.)" where sessions can be renamed.

## [1.0.0] - 2026-12-03

The first release: a marketplace of seven Claude Code plugins.

### `roommates` (core)

- `/roommates:setup`, which checks dependencies, writes the config, links the CLIs and installs
  the services you pick, asking before each step.
- `roommates doctor`: every installed plugin's checks plus the cross-plugin ones (config keys,
  shims, services), with `--json`.
- `roommates config init | show | validate | edit | path`: one commented config file stitched
  from every plugin, checked by the same parser the plugins use on Python 3.9.
- `roommates link`: shims in `~/.local/bin` that survive plugin updates.
- `roommates services`: plugins' background jobs as systemd user units or launchd agents.

### `roommates-browser`

- `browser-up` starts a dedicated Chrome (own profile, CDP port, flags that keep background
  windows rendering) on Linux, macOS and WSL2.
- `browser-mcp` installs a pinned `@playwright/mcp` and runs one shared HTTP server for every
  session.
- `browser-lock`: a window per session under a lease, a lock the human can take over, narration
  in the pill (`say`), and an action cursor.
- A `SessionEnd` hook that frees the session's window, and the `browser` skill.

### `roommates-guards`

- `self-match-guard`: denies a `pgrep -f` / `pkill -f` whose pattern matches its own shell, with
  the fixed command.
- `agent-model-nudge`: asks a read-only helper to run on the cheaper model, once.
- `write-guard`: asks or denies on commands that match your rules; off by default, fails closed.
- `context-nudge`: past a context size, reminds the agent to offer a handoff.

### `roommates-memory`

- `heavy-cmd-guard`: caps jest and vitest workers, denies process fan-outs, holds heavy commands
  until RAM allows, and books their memory so two sessions can't spend the same gigabytes.
- `mem-watch`: warns, stops idle sessions, and as a last resort stops the biggest agent job.
- `stop-idle-sessions`: stops idle Claude Code sessions; the chats stay resumable.
- An earlyoom template for Linux.

### `roommates-dev`

- `dev-server`: runs dev servers with port ownership; refuses a taken port and names its owner.
- `test-pg`: a throwaway Postgres per session in Docker or Podman, in RAM, with migrations.
- `pg-mcp`: one shared Postgres MCP server per database, read-only by default.
- The `dev-servers` skill.

### `roommates-sessions`

- `session-digest` and the `pickup` skill: a budgeted digest of an old session.
- `handoff-save` and the `handoff` skill: a short prompt for a fresh session.
- `worktree-sweep`: removes worktrees that are clean, pushed, unused and quiet, never with
  `--force`.
- `worktree-move` and the `to-worktree` / `to-checkout` skills: move uncommitted work without
  the shared `git stash`.

### `roommates-prompt-lint`

- `prompt-budget` and the `prompt-lint` skill: measures what every session loads against
  budgets, flags duplicated lines and broken `@imports`, exits 1 when over (for CI).

### Repo

- CI: tests on Linux and macOS with Python 3.9 and 3.12, the browser's Node tests in headless
  Chromium, plugin validation, ruff, shellcheck and a Markdown link check.
- `scripts/check` runs the same checks locally; `scripts/sync-common` vendors the shared library
  into each plugin.
- Demo Shop (`examples/demo-app/`), a small local web app for the guide, demos and browser
  tests.
- `scripts/record-demo/`, which records the README's GIF and screenshots in a container.
- Benchmarks in `bench/` for every number in the docs.

[Unreleased]: https://github.com/jakezhiming/roommates/compare/v1.2.0...main
[1.2.0]: https://github.com/jakezhiming/roommates/releases/tag/v1.2.0
[1.1.0]: https://github.com/jakezhiming/roommates/releases/tag/v1.1.0
[1.0.1]: https://github.com/jakezhiming/roommates/releases/tag/v1.0.1
[1.0.0]: https://github.com/jakezhiming/roommates/releases/tag/v1.0.0
