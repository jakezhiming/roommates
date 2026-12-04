# 1. Install

## What you need

Python 3.9 or newer and git, for everything. The rest depends on which plugins you install.

| | Linux | macOS | WSL2 |
|---|---|---|---|
| Python 3.9+ | your distro's `python3` | the one that comes with the Command Line Tools (`xcode-select --install`) | the distro's `python3` |
| Node 22+ (browser) | any install on PATH, or nvm | same | inside the distro, not Windows Node |
| Chrome or Chromium (browser) | `google-chrome` or `chromium` on PATH | `/Applications/Google Chrome.app` | Windows Chrome by default (needs mirrored networking, see below), or a Linux Chrome under WSLg |
| Docker or Podman (`test-pg`) | Docker Engine or Podman | Docker Desktop | Docker Desktop with WSL integration, or Docker in the distro |
| uv (`pg-mcp`) | [docs.astral.sh/uv](https://docs.astral.sh/uv/) | same | same |
| Background services | systemd user units | launchd, built in | systemd, which must be turned on in WSL |
| Notifications (`mem-watch`) | `notify-send` | `osascript`, built in | a Windows toast through `powershell.exe` |

On macOS, `python3` is a stub until the Command Line Tools are installed. The hooks fail open, so
without a working `python3` they do nothing; the write guard, if you turn it on, blocks instead.

**WSL2 and Windows Chrome.** The browser module drives the Chrome you see on your Windows
desktop. For WSL to reach it on `localhost:9222`, turn on mirrored networking: in
`%UserProfile%\.wslconfig` on Windows, add

```ini
[wsl2]
networkingMode=mirrored
```

then run `wsl.exe --shutdown` from Windows and reopen the distro. If you'd rather not, set
`wsl_use_linux_chrome = true` under `[browser]` to use a Linux Chrome under WSLg instead.

## Install the plugins

In Claude Code:

```
/plugin marketplace add jakezhiming/roommates
/plugin install roommates@roommates
/plugin install roommates-browser@roommates
/plugin install roommates-guards@roommates
/plugin install roommates-memory@roommates
/plugin install roommates-dev@roommates
/plugin install roommates-sessions@roommates
/plugin install roommates-prompt-lint@roommates
```

Or from a shell, `claude plugin marketplace add jakezhiming/roommates` and then
`claude plugin install <plugin>@roommates` for each. The guide uses all seven; install fewer if
you like. `roommates` (the core) is the one every setup needs.

Hooks, skills and the browser's MCP server load when a session starts, so start a new session
after installing.

## Run `/roommates:setup`

In the new session, type `/roommates:setup`. It shows what it would do before each step and
waits for a yes. Nothing is written without one.

1. **What's installed.** It runs `roommates doctor --json` and tells you the platform, which
   roommates plugins it found and whether a config file exists.
2. **Dependencies.** Every missing piece, grouped by plugin, with the command to install it.
   It never installs system packages itself.
3. **Config.** It shows what `roommates config init` would write, then asks up to four
   questions, only for plugins you installed: which folders hold your repos (for the worktree
   sweep), whether to turn on the write guard, which Chrome to use, and the name of each
   database you want a shared MCP server for, plus the name of the variable that will hold its
   URL. It never asks for the URL itself: you put `APP_DEV_DATABASE_URL=postgresql://...` in
   `~/.config/roommates/secrets.env` yourself (it's created with mode 600).
4. **Link.** `roommates link` writes small shims into `~/.local/bin` so the CLIs work in your
   own terminal and in services, and keep working after a plugin update. If `~/.local/bin`
   isn't on your PATH it prints the `export PATH=...` line to add to `~/.bashrc` or `~/.zshrc`.
5. **Services.** It lists the background jobs the plugins offer and installs the ones you pick:
   `roommates-browser-mcp` (the shared browser server), `roommates-mem-watch` (every minute),
   `roommates-stop-idle-sessions` and `roommates-worktree-sweep` (every 30 minutes). None is
   required for this guide except the browser server, which you can also run by hand.
6. **Check.** It runs `roommates doctor` and reports anything that failed.

What it writes: `~/.config/roommates/config.toml` (every installed plugin's settings at their
defaults, with comments, plus your answers), an empty `~/.config/roommates/secrets.env`, shims in `~/.local/bin`,
and the unit files of the services you chose (`~/.config/systemd/user/` on Linux and WSL,
`~/Library/LaunchAgents/` on macOS).

## Start the browser

The shared Chrome isn't a service; start it once per boot, from a session or your terminal:

```
$ browser-up
up: started Chrome/147.0.7727.15 on http://127.0.0.1:9222 (pid 48213), profile ~/.local/share/roommates/chrome-profile
$ browser-mcp --install             # once: installs the pinned @playwright/mcp
$ roommates services install browser-mcp
```

It uses its own profile, not your everyday one, so agents never see your logins. To watch the
windows you need a display; on a machine without one (a server, a container), use
`browser-up --headless`. On Linux, use Google Chrome or a Chromium that isn't a snap: Ubuntu's
`chromium-browser` package installs a snap, which I haven't tested with a profile under a hidden
folder. If you skipped
the service, run `browser-mcp` in a spare terminal instead. Then start a new session: `/mcp`
should list the plugin's `browser` server as connected.

## Read `roommates doctor`

Run it any time something seems off. Each plugin's checks print under its name, one line each:

```
$ roommates doctor
roommates 1.2.0 on wsl (Linux 6.6.114.1-microsoft-standard-WSL2, Python 3.12.3)
Claude Code: 2.1.323 (Claude Code)
config: ~/.config/roommates/config.toml parses

roommates-memory  1.2.0, installed: ~/.claude/plugins/cache/roommates/roommates-memory/1.2.0
  ok python: 3.12.3
  ok memory source: /proc/meminfo
  ok config: [memory] valid
  ok thresholds: 19.5 GB RAM: heavy commands leave 2.9 GB, warn < 3.9, stop idle sessions < 2.3, stop an agent job < 1.2 GB RAM
  ok hook: heavy-cmd-guard on

roommates-sessions  1.2.0, installed: ~/.claude/plugins/cache/roommates/roommates-sessions/1.2.0
  ok git: 2.43
  ok config: [sessions] is valid
  warn worktree-roots: empty, so worktree-sweep does nothing; set [sessions] worktree_roots = ["~/code"]
  ok stale-worktrees: not checked: worktree_roots is empty
...
44 ok, 4 warn, 0 fail
```

(Trimmed from a run with every plugin installed and nothing set up yet. The four warnings were
all setup still to do: `~/.local/bin` not on PATH, the shared browser server not installed, no
worktree roots, no session transcripts yet. Chrome not running yet is an `ok` line: sessions
start it when they need it.)

A full report, from a machine with the browser set up but no Docker:

![roommates doctor output: a header with the platform and config path, then each of the seven plugins with its ok lines (python, config, node, chrome, cdp, the MCP server, hooks, thresholds, shims) and three warnings (earlyoom not installed, no Docker or Podman, no session transcripts), ending 43 ok, 3 warn, 0 fail](../assets/doctor.png)

It was rendered in the demo container from a repo checkout (`roommates doctor --from-checkout`),
which is why it says `checkout:` instead of `installed:` and that Claude Code isn't on PATH.

- `ok` is fine. `warn` means something optional is missing or looks off; the line says what and
  usually how to fix it. `fail` means a plugin won't work until you fix it, and the command
  exits 1.
- `roommates doctor --plugin memory` runs one plugin's checks; `--json` is for scripts.
- A `warn config: browsr.cdp_port: no installed plugin reads it` line is almost always a typo.

Next: [A first parallel run](02-first-parallel-run.md).
