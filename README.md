# roommates

House rules for running many Claude Code sessions on one machine.

![Three Claude Code sessions driving their own windows of one shared Chrome, with orange cursors, while a person takes control of one window](docs/assets/demo.gif)

*Several sessions share one Chrome, each in its own window. The pill at the top shows the
session's title and current step, the orange cursor shows where the agent clicks, and halfway
through a person clicks Take control in one window, uses it, and hands it back.*

roommates is a set of Claude Code plugins. It doesn't change how an agent thinks or works. It
settles what parallel sessions share on one machine while they run: the browser, dev-server
ports, test databases, RAM, worktrees and context. Each part is its own plugin, so you install
only what you want. Only two of them, guards and memory, hook into every command.

## Install

In Claude Code:

```
/plugin marketplace add jakezhiming/roommates
/plugin install roommates@roommates
```

Then add the modules you want (each is described [below](#the-modules)):

```
/plugin install roommates-browser@roommates
/plugin install roommates-guards@roommates
/plugin install roommates-memory@roommates
/plugin install roommates-dev@roommates
/plugin install roommates-sessions@roommates
/plugin install roommates-prompt-lint@roommates
```

The same from a shell:

```sh
claude plugin marketplace add jakezhiming/roommates
claude plugin install roommates@roommates
claude plugin install roommates-memory@roommates    # and so on
```

You need Python 3.9 or newer and git. The browser module also needs Node 22+ and Chrome or
Chromium; `test-pg` needs Docker or Podman; the shared Postgres MCP server needs
[uv](https://docs.astral.sh/uv/). Everything runs on Linux, macOS and WSL2 (see
[what's tested where](#whats-tested-where)).

## Get started

1. Run `/roommates:setup` in a session. It checks what's installed and what's missing, writes
   one commented config file, links the CLIs for use outside sessions and installs the
   background jobs you pick. It asks before each step.
2. Start your sessions as usual. Hooks apply from the next session you start.

New here? The [guide](docs/guide/README.md) walks through a first real parallel run: three
sessions on a small demo shop, each with its own worktree and dev server, two of them sharing
one browser. `roommates doctor` tells you what's wrong when something is.

## Why I built this

I run many Claude Code sessions in parallel on one laptop, usually five to ten, each on its own
branch. One agent alone is fine. Together they act like roommates who each think they live
alone.

What kept going wrong:

- **The browser.** One session navigated the tab another session was halfway through testing,
  or the tab I was reading.
- **Ports.** A second session ran `npm run dev`, found port 3000 taken by another branch's
  server, and tested that branch instead of its own change. It reported success.
- **Memory.** Three sessions started uncapped jest at the same moment. Each started a worker per
  core, and the laptop went into swap.
- **The shell.** A `pgrep -f job.py` wait loop never ended, because the pattern matched the
  loop's own `bash -c` command line.
- **Worktrees.** Sessions that crashed or were stopped left theirs behind. After a month nobody
  knew which of twenty were safe to delete.
- **Context.** A session dragging 400k tokens of history took on one more task, and every turn
  of it paid for all of that.

Each fix started as a one-off script or hook in my own setup. roommates is those scripts cleaned
up, made configurable, tested, and split into plugins you can take one at a time.

## The modules

| Plugin | What it does | Hooks | Page |
|---|---|---|---|
| `roommates` | `/roommates:setup`, and the `roommates` CLI: `doctor`, `config`, `link`, `services` | none | [core](docs/modules/core.md) |
| `roommates-browser` | one shared Chrome and Playwright MCP server; a window per session, a lock you can take over, narration, a visible cursor | adds an MCP server; a `SessionEnd` hook frees the window | [browser](docs/modules/browser.md) |
| `roommates-guards` | catches self-matching `pgrep -f`, read-only helpers on the expensive model, risky writes (opt-in), long context | **yes**: every Bash, Monitor and Agent call, every prompt | [guards](docs/modules/guards.md) |
| `roommates-memory` | caps test workers, denies fan-outs, holds heavy commands until RAM allows; `mem-watch`, `stop-idle-sessions` | **yes**: every Bash call | [memory](docs/modules/memory.md) |
| `roommates-dev` | `dev-server` with port ownership, `test-pg` throwaway Postgres, `pg-mcp` shared database MCP | none | [dev](docs/modules/dev.md) |
| `roommates-sessions` | `session-digest`, `handoff`, `pickup`, `worktree-sweep`, `to-worktree` / `to-checkout` | none | [sessions](docs/modules/sessions.md) |
| `roommates-prompt-lint` | `prompt-budget`: measures what every session loads against size budgets | none | [prompt-lint](docs/modules/prompt-lint.md) |

### roommates (core)

Seven plugins read one config file and some run as services outside any session, so when
something breaks the cause is often in another plugin. `roommates doctor` runs every plugin's
checks in one go. `roommates link` writes shims into `~/.local/bin` that survive plugin updates,
because Claude Code moves a plugin to a new versioned folder on every update and a systemd unit
pointing at the old one stops with `status=203/EXEC`. [More](docs/modules/core.md).

### roommates-browser

Without it, a session whose MCP connection is new starts on whatever tab Chrome lists first,
usually someone else's, and you can click into a window an agent is driving and break its run.
With it, every session gets its own window under a lease that dies with the session. While the
agent drives, your clicks and keys don't reach the page; the pill's **Take control** hands it to
you. `browser-lock say "Checking the cart total"` shows each step in the pill.
[More](docs/modules/browser.md).

### roommates-guards

Four hooks. `self-match-guard` denies `pgrep -f job.py` when the pattern matches its own shell,
and gives the fixed command (`pgrep -f '[j]ob.py'`). `agent-model-nudge` asks a read-only helper
to run on the cheaper model, once. `write-guard` asks or denies on commands that match your own
rules (`git push origin main`); it is off until you turn it on, and then it fails closed.
`context-nudge` reminds the agent to offer a handoff past 250k tokens. [More](docs/modules/guards.md).

### roommates-memory

On a 12-core laptop, three sessions running `npx jest` start 33 workers between them. The hook
rewrites that to `npx jest --maxWorkers=4`, denies one command that starts more than 4
interpreters at once, and holds a heavy command (tests, type check, build, dev server) until
there is RAM for it. It books the memory each one will use, so two sessions can't both spend the
same free gigabytes. `mem-watch` warns and, as a last resort, stops the biggest agent job.
[More](docs/modules/memory.md).

### roommates-dev

`dev-server run web --port 3000 -- npm run dev` refuses a taken port and names who holds it
("taken by dev-server 'web' from session 4f2a91c0, cwd ..."), so a session never tests another
branch's server by mistake. `test-pg start` gives each session its own Postgres in RAM on its own
port, with your migrations applied. `pg-mcp` runs one shared Postgres MCP server per database,
read-only by default, instead of one per session. [More](docs/modules/dev.md).

### roommates-sessions

`/roommates-sessions:handoff` writes a short prompt for a fresh session and copies it;
`/roommates-sessions:pickup checkout flow` reads a budgeted digest of an old session instead of
its whole transcript. `worktree-sweep` removes worktrees that are clean, pushed, unused and quiet,
never with `--force`. `to-worktree` moves uncommitted work out of the main checkout without
touching the shared `git stash`. [More](docs/modules/sessions.md).

### roommates-prompt-lint

Every session sends your CLAUDE.md files, rules, memory index and every skill description on
every turn. `prompt-budget` measures that against budgets, flags duplicated lines and broken
`@imports`, and exits 1 when something is over, so it can run in CI. No model calls.
[More](docs/modules/prompt-lint.md).

## Where it fits

**Next to workflow stacks.** pstack, superpowers, the official Anthropic plugins and similar
collections shape how one agent works: playbooks, review loops, specialised agents. None of them
settles what parallel sessions share at runtime. roommates is that other half. Use both: run your
workflow stack inside each session and roommates underneath.

**Claude in Chrome or roommates-browser.** Claude in Chrome drives your own, signed-in Chrome,
and it is the right tool for looking at a real site as yourself. roommates-browser is for agents
testing an app you're building while you watch. That job needs a dedicated profile away from your
logins, several sessions at once (an open issue,
[anthropics/claude-code#15193](https://github.com/anthropics/claude-code/issues/15193), reports
sessions on the extension navigating each other's tabs), Playwright's automation tools (viewport
emulation, init scripts, waiting on a network response, traces), WSL2 and headless support, and
CDP access for the per-session windows and the lock. The longer version is in
[DESIGN.md](DESIGN.md#why-playwright-mcp-and-not-claude-in-chrome).

**Related tools:**

| Tool | What it does | How it relates |
|---|---|---|
| claude-squad, ccmanager and other session managers | start agents in tmux panes and worktrees | They start and organise sessions; roommates handles what those sessions then share. Use together. |
| Claude Code worktrees and agent teams | isolate each agent's files | Files are isolated; ports, browser, database and RAM are not. |
| container-use | a container and branch per agent | Isolates by replacing the host. roommates is for agents on the real host, sharing a browser you can watch. |
| Playwright MCP (`@playwright/mcp`) | browser automation over MCP, HTTP transport, CDP attach | The base roommates-browser builds on. It adds a window per session, leases, the lock, narration and the cursor. |
| portless | stable named `.localhost` URLs for dev servers | Closest to `dev-server`, which adds ownership: who started what, refusal naming the owner, stop by worktree. Use together. |
| [agent-throttle](https://github.com/lucasrosati/agent-throttle) | a machine-wide test semaphore and a worker-cap hook | Overlaps with the memory module only. |

## What's tested where

CI runs on every push: `pytest` on `ubuntu-24.04` and `macos-15` with Python 3.9 and 3.12; the
browser module's Node tests on Ubuntu with Node 22 and Playwright's headless Chromium;
`claude plugin validate` on the marketplace and `--strict` on each plugin; ruff, shellcheck and
the Markdown link check. The author's machine is Linux under WSL2.

| Module | Linux (CI) | macOS (CI, unit tests only) | WSL2 (author's machine) | Not run anywhere yet |
|---|---|---|---|---|
| core | all tests | all tests; launchd against a fake `launchctl` | tests; `services install --dry-run` | a real systemd or launchd install |
| browser | Python tests; Node e2e in headless Chromium | Python tests | all tests and benchmarks, headless Chromium | macOS Chrome, Windows Chrome from WSL2, WSLg, a headed Chrome, a real mouse, the service |
| guards | all tests | all tests, plus the real BSD `pgrep` check | all tests | the older `Task` tool name |
| memory | all tests, fake process tables | all tests; memory never read on a real Mac | tests; hook fed real events, `mem-watch --status` and `--dry-run`, `stop-idle-sessions --dry-run` | the stop and kill paths for real; the hook as an installed plugin in a live session |
| dev | all tests, including the real-Docker `test-pg` and `pg-mcp` tests | all tests | tests; Docker integration: a real `test-pg` container and `postgres-mcp` over HTTP | Podman, the macOS `lsof` path, the services |
| sessions | all tests | all tests | everything, by hand too | macOS `ps`/`lsof`/`pbcopy`, a real Windows clipboard |
| prompt-lint | all tests | all tests | all tests | the macOS managed-policy path |

Each module page ends with its own "untested" list, in more detail.

## Numbers

Every number here comes from a script in [`bench/`](bench/) that you can rerun. Both were run on
a 24-core laptop under WSL2 with about 19.5 GB of RAM.

- **One shared browser server instead of one per session**: with five sessions, five stdio
  Playwright MCP servers use 663 MB together; one shared HTTP server with five clients uses
  140 MB. Each extra session costs about 133 MB the first way and about 1 MB the second (sum of
  server RSS after each client has connected; Chromium not counted).
  [bench/browser/results.md](bench/browser/results.md)
- **What the browser lock adds per action**: about 1 ms for the round trip that lets the agent's
  input through; 18 to 32 ms on an MCP `browser_click` that takes about 540 ms (median of 30 runs
  per state, five runs). [bench/browser/results.md](bench/browser/results.md)
- **Memory hook cost**: 25.3 ms median per Bash call for a command that can't be heavy (300 runs,
  as a process the way Claude Code runs it). Starting Python and importing the shared library
  alone takes 24.3 ms. [bench/memory/results.md](bench/memory/results.md)
- **Memory booking**: three processes start the same 3 GB command at one instant with RAM for
  one. With bookings exactly one runs, in 20 of 20 trials; without them all three run every time.
  [bench/memory/results.md](bench/memory/results.md)

## Config and kill switches

Every plugin reads one file, `~/.config/roommates/config.toml` (`$ROOMMATES_CONFIG` moves it).
Every key is optional. `roommates config init` writes a commented copy with the defaults,
`roommates config validate` checks it. Database URLs go in `~/.config/roommates/secrets.env`
(mode 600), never in the config.

Every hook has a switch under `[hooks]`:

```toml
[hooks]
heavy-cmd-guard = false
```

For one session, set `ROOMMATES_DISABLE` when you start Claude Code, with hook names or `all`:

```sh
ROOMMATES_DISABLE=heavy-cmd-guard claude
ROOMMATES_DISABLE=all claude
```

Every hook fails open: if it crashes or the config is broken, the command runs as if the hook
weren't there, and the error goes to `~/.cache/roommates/hooks.log`. The write guard is the one
exception: once you turn it on, a broken guard blocks instead of letting the command through.

## Uninstall

```sh
roommates services uninstall --all    # every unit or agent roommates installed
roommates link --remove               # every roommates shim in ~/.local/bin
claude plugin uninstall roommates-memory@roommates    # and so on, for each plugin
rm -r ~/.config/roommates ~/.local/state/roommates ~/.cache/roommates
```

Run them in this order, before you uninstall the core plugin: the `roommates` command goes
with it. Details in
[docs/modules/core.md](docs/modules/core.md#uninstall-everything).

## Contributing, security, license

- [CONTRIBUTING.md](CONTRIBUTING.md): how to run the checks, the code rules, how to add a plugin.
- [DESIGN.md](DESIGN.md): how the pieces fit together and why.
- [SECURITY.md](SECURITY.md): report security problems privately, not in a public issue.
- [CHANGELOG.md](CHANGELOG.md).
- roommates never phones home: no telemetry, no update checks.
- [MIT License](LICENSE).
