# roommates

[![CI](https://github.com/jakezhiming/roommates/actions/workflows/ci.yml/badge.svg)](https://github.com/jakezhiming/roommates/actions/workflows/ci.yml)

House rules for running many coding-agent sessions on one machine. roommates is a set of plugins,
built for Claude Code and also loaded by Codex CLI and Grok Build, that settles what parallel
sessions share while they run: the browser, dev-server ports, test databases, RAM, worktrees and
context. It doesn't change how an agent thinks or works.

![Three browser windows of one shared Chromium, each with an orange frame and a pill naming its session and current step, next to a terminal listing three browser leases; a person clicks Take control in one window, uses it and hands it back](docs/assets/demo.gif)

*Three sessions share one Chromium, a window each. They are scripted stand-ins, not Claude Code:
each is its own process with its own lease and MCP connection, driving the real shared browser
server and lock. The person is real X input. Made by [`scripts/record-demo/`](scripts/record-demo/README.md).*

## Install

```
/plugin marketplace add jakezhiming/roommates
/plugin install roommates@roommates
/plugin install roommates-browser@roommates      # and any of the modules below
```

The other modules are `roommates-guards`, `-memory`, `-dev`, `-sessions` and `-prompt-lint`
(`claude plugin install <name>@roommates` from a shell). Then, in a new session, run
`/roommates:setup`: it checks dependencies, writes one commented config, links the CLIs and
installs the background jobs you pick, asking before each step. You need Python 3.9+ and git;
the browser also needs Node 22+ and Chrome or Chromium, `test-pg` Docker or Podman, `pg-mcp`
[uv](https://docs.astral.sh/uv/). The [guide](docs/guide/README.md) walks through a first
parallel run on a small demo shop.

Want only handoff and pickup between sessions? Install `roommates-sessions` on its own: it needs
no other module. The core plugin only adds terminal shims and the worktree-sweep timer.

roommates sends nothing out: no telemetry, no update checks. Everything it talks to is on your
machine, such as Chrome's debugging port and your dev servers. The only downloads are what a
module needs, when you install or first run it: `@playwright/mcp` and `postgres-mcp` at pinned
versions, and the `postgres:17-alpine` image for `test-pg`.

### Other agents

Codex CLI and Grok Build load these same plugins. Under both, roommates tells their sessions
apart, and the shell-command guards (memory, self-match, write) work: checked live on Codex
0.173.0 and Grok Build 2.0.9. Under Grok, `dev-server` and the browser work too. The session
skills haven't been run under either yet. `pickup` and the context nudge read Claude Code
transcripts only. Antigravity isn't supported yet. [docs/harnesses.md](docs/harnesses.md) has
what each harness gives and what was checked.

```sh
codex plugin marketplace add jakezhiming/roommates
codex plugin add roommates-guards@roommates     # and any other module
~/.codex/plugins/cache/roommates/roommates/*/bin/roommates link   # CLIs on PATH, via ~/.local/bin
```

Codex asks you to trust the new hooks at its next start. A Codex hook can't ask the user, so
there a write-guard `ask` rule blocks the command instead, and you run it yourself with `!`.
Grok Build needs no install step: it loads the plugins you installed in Claude Code. Neither puts
a plugin's `bin/` on PATH, so the CLIs run through the `roommates link` shims.

Codex's sandbox hides other sessions' processes, keeps roommates' state read-only and blocks
localhost. Inside it `dev-server`, `test-pg`, `browser-lock` and `worktree-sweep` refuse to run
(they would mistake every other session for a dead one). With on-request approvals the model asks
to run them outside the sandbox, or a Codex rule allows them without asking (see
[docs/harnesses.md](docs/harnesses.md#codexs-sandbox-and-the-roommates-clis)). Codex
also doesn't expand the port variable in the browser's `.mcp.json`; add this to
`~/.codex/config.toml`:

```toml
[mcp_servers.browser]
url = "http://localhost:18510/mcp"
```

To uninstall from Codex: `codex plugin remove <name>@roommates` for each module, then
`codex plugin marketplace remove roommates`.

## Why I built this

I run five to ten Claude Code sessions at once on one laptop, each on its own branch. One agent
alone is fine. Together they act like roommates who each think they live alone:

- **The browser.** One session navigated the tab another was halfway through testing, or the one I was reading.
- **Ports.** A session found port 3000 taken, tested another branch's server, and reported success.
- **Memory.** Three sessions started uncapped jest at once, a worker per core each, and the laptop swapped.
- **The shell.** A `pgrep -f job.py` wait loop never ended: it matched its own `bash -c` line.
- **Worktrees.** Crashed sessions left theirs behind; nobody knew which of twenty were safe to delete.
- **Context.** A session with 400k tokens of history took one more task, and every turn paid for it.

## The modules

| Plugin | What it prevents | Hooks | Page |
|---|---|---|---|
| `roommates` | broken services and shims after a plugin update; one `doctor` for everything | none | [core](docs/modules/core.md) |
| `roommates-browser` | sessions driving each other's tabs, and you clicking into an agent's run | `SessionEnd` only | [browser](docs/modules/browser.md) |
| `roommates-dev` | a session testing another branch's dev server; tests sharing one database | none | [dev](docs/modules/dev.md) |
| `roommates-memory` | parallel test runs and builds pushing the machine into swap | every Bash and Monitor call | [memory](docs/modules/memory.md) |
| `roommates-sessions` | abandoned worktrees; long sessions you can't hand off or pick up | none | [sessions](docs/modules/sessions.md) |
| `roommates-guards` | self-matching `pgrep -f`, helpers on the expensive model, risky writes, long context | every Bash, Monitor and Agent call, every prompt | [guards](docs/modules/guards.md) |
| `roommates-prompt-lint` | always-loaded CLAUDE.md, rules and skills growing past budget | none | [prompt-lint](docs/modules/prompt-lint.md) |

## How this was built

Each fix started as a script or hook in my own setup, written over months of running many
sessions in parallel. For this public version I wrote the brief and made the calls: the scope,
the split into seven plugins, what to drop, how to position it, and when it was good enough.
Claude Code sessions, run in parallel in their own worktrees, wrote the code, tests and docs,
each module as its own pull request that was reviewed and integrated. Independent agent audits
(leaks, a fresh install, code review, docs accuracy, a hiring-manager read) then checked the
result, and their findings were fixed in follow-up pull requests. The commit history shows this
plainly: one evening, every commit co-authored with Claude. The decisions and their reasons are
in [DESIGN.md](DESIGN.md); the work is in the
[closed pull requests](https://github.com/jakezhiming/roommates/pulls?q=is%3Apr+is%3Aclosed).

## Where it fits

**Next to workflow stacks.** pstack, superpowers, the official Anthropic plugins and similar
collections shape how one agent works; none settles what parallel sessions share at runtime. Run
your stack inside each session and roommates underneath. Session managers (claude-squad,
ccmanager) and container-use start or isolate agents, portless names dev-server URLs, and
[agent-throttle](https://github.com/lucasrosati/agent-throttle) caps test runs; roommates is for
what agents on one real host still share. [DESIGN.md](DESIGN.md#prior-art-and-what-is-new)
compares them.

**Claude in Chrome or roommates-browser.** Claude in Chrome drives your own signed-in Chrome:
right for looking at a real site as yourself. roommates-browser is for agents testing your app
while you watch: a dedicated profile, many sessions at once (an open issue,
[anthropics/claude-code#15193](https://github.com/anthropics/claude-code/issues/15193), reports
sessions on the extension navigating each other's tabs), Playwright's tools, WSL2 and headless.
[More](DESIGN.md#why-playwright-mcp-and-not-claude-in-chrome).

## What's tested where

CI runs `pytest` on `ubuntu-24.04` and `macos-15` with Python 3.9 and 3.12 (pull requests:
macOS on 3.9 only), the browser's Node tests in headless Chromium, `claude plugin validate`,
ruff, shellcheck and a link check. While the repo was private it ran a reduced set: Linux on
Python 3.12, without the browser and validate jobs. Since 1.0.1 every hook has also fired in a
live Claude Code session, and the installed browser plugin has driven Windows Chrome from one.
Since 1.1.0 the guards and the memory hook have also run live under Codex CLI 0.173.0
(headless and its terminal app) and Grok Build 2.0.9 (headless); see [docs/harnesses.md](docs/harnesses.md).

| Module | Linux CI | macOS CI | WSL2 (my machine) | Not run anywhere yet |
|---|---|---|---|---|
| core | all tests | all tests; launchd against a fake `launchctl` | all tests; a real systemd install of four services | a real launchd install |
| browser | Python tests; Node e2e in headless Chromium | Python tests | all tests and benchmarks; headed Chromium under Xvfb, real X input (demo recording); Windows Chrome driven from a live session; the service under systemd | macOS Chrome, WSLg |
| guards | all tests | all tests, plus the real BSD `pgrep` check | all tests; each hook in a live session; under Codex and Grok Build | the older `Task` tool name; interactive Grok sessions |
| memory | all tests, fake process tables | all tests | all tests; `mem-watch --status` and `--dry-run` for real; the hook in a live session, also under Codex and Grok Build; the timers under systemd | the stop and kill paths for real; memory read on a real Mac |
| dev | all tests; a real `test-pg` container (the `pg-mcp` one skips: CI has no `uv`) | all but the Docker tests | all tests, including a real `test-pg` container and `postgres-mcp` over HTTP | Podman, macOS `lsof`, the `pg-mcp` service |
| sessions | all tests | all tests | all tests, and by hand | macOS `ps`/`lsof`/`pbcopy`, a real Windows clipboard |
| prompt-lint | all tests | all tests | all tests | the macOS managed-policy path |

## Numbers

From the three scripts in [`bench/`](bench/), run on a 24-core laptop under WSL2 with 19.5 GB of
RAM; each states its method.

- [Browser](bench/browser/results.md): five stdio Playwright MCP servers use 663 MB, one shared
  HTTP server with five clients 140 MB. The lock adds 18 to 32 ms to a 540 ms `browser_click`.
- [Memory](bench/memory/results.md): the hook costs 25.3 ms median per Bash call, nearly all of it
  Python starting. Three processes start a 3 GB command with RAM for one: with bookings exactly
  one runs (20 of 20 trials), without them all three.
- [Guards](docs/modules/guards.md#install-and-configure): 26 to 31 ms per hook call; the write
  guard 2.3 ms while off, 57.5 ms with 10 rules.

## Config and kill switches

One file, `~/.config/roommates/config.toml`, every key optional ([`roommates config`](docs/modules/core.md#config)).
Each hook has a switch under `[hooks]` (`heavy-cmd-guard = false`); `ROOMMATES_DISABLE=heavy-cmd-guard claude`
(or `=all`) turns hooks off for one session. Every hook fails open and logs to
`~/.cache/roommates/hooks.log`; the write guard, once you turn it on, fails closed.

## Uninstall

First quit the dedicated Chrome (close its windows, or `pkill -f '[r]oommates/chrome-profile'`)
and a `browser-mcp` running in a terminal. Skip the lines for modules you don't have.

```sh
test-pg stop --all; dev-server stop --all   # test databases and tracked dev servers
roommates services uninstall --all          # every unit or agent roommates installed
roommates link --remove                     # every roommates shim in ~/.local/bin
claude mcp remove --scope user app-dev      # each pg-mcp entry you added
uv tool uninstall postgres-mcp              # if `pg-mcp install` put it there
claude plugin uninstall roommates-browser@roommates   # each plugin, the core last
claude plugin marketplace remove roommates
rm -r ~/.config/roommates ~/.local/state/roommates ~/.cache/roommates
rm -r ~/.local/share/roommates              # the Chrome profile (may hold logins), @playwright/mcp
```

On WSL2, also delete the Windows Chrome profile, `%LOCALAPPDATA%\roommates`, from Windows.
[Why this order](docs/modules/core.md#uninstall-everything).

## More

[Guide](docs/guide/README.md) · [DESIGN.md](DESIGN.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md) ·
[CHANGELOG.md](CHANGELOG.md) · [MIT License](LICENSE)
