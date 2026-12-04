# Core (`roommates`)

The core plugin holds the parts every other roommates plugin leans on: one `roommates` command
and the `/roommates:setup` skill. It has no hooks, so installing it changes nothing about how a
session behaves.

| Command | What it does |
|---|---|
| `roommates doctor` | runs every installed roommates plugin's checks, plus the ones that look across plugins |
| `roommates config` | writes the commented config file, shows what is in effect, validates it |
| `roommates link` | puts a stable shim for every roommates CLI in `~/.local/bin` |
| `roommates services` | installs the plugins' background jobs as systemd user units or launchd agents |
| `roommates version` | prints the version |

Every command has `--help` with examples, and everything that writes has `--dry-run`.

## Install and set up

```
/plugin marketplace add jakezhiming/roommates
/plugin install roommates@roommates
/roommates:setup
```

`/roommates:setup` walks through the rest and asks before each step: it checks what's installed
and what's missing, writes the config, links the CLIs and installs the services you pick. You can
do the same by hand with the commands below. Inside a session the plugin's `bin/` is on PATH, so
`roommates` just works there; outside one, run `roommates link` first, through the installed
copy: `python3 ~/.claude/plugins/cache/roommates/roommates/*/bin/roommates link` (with one
version installed, the `*` matches only it).

Which plugins the commands act on: the ones Claude Code installed from the `roommates`
marketplace, read from `~/.claude/plugins/installed_plugins.json` (or the newest version in the
plugin cache when that file is missing). `--plugin-dir DIR` adds a plugin folder, and
`--from-checkout` uses the `plugins/` of the repo checkout the command runs from; both win over an
installed plugin of the same name, which is how I test a change before releasing it. Both go
after the subcommand: `roommates doctor --from-checkout`, not `roommates --from-checkout doctor`.

## doctor

**The gotcha.** Seven plugins, each with its own dependencies (Node for the browser, Docker for
test databases, systemd for timers), one config file they all read, and services that run outside
any session. When something doesn't work, the cause is usually in a different plugin from the
one that failed: the browser MCP server is down because its service runs a shim that was never
linked.

**What it does.** `roommates doctor` runs each installed plugin's `doctor.py` (in parallel, 10 s
each, `--timeout` to change it) and prints its `ok` / `warn` / `fail` lines under the plugin's
name. Each `doctor.py` runs in the directory you ran `roommates doctor` from, so checks about a
project (prompt-lint's budget) measure that project. A `doctor.py` that hangs is stopped with everything it started, and counts as a `fail`.
Then the checks only the core can make:

- **config**: the file parses, and every key in it is one some installed plugin reads. A key
  nobody reads is usually a typo (`[browsr]`). Keys for a roommates plugin that isn't installed
  (left over, or not installed yet) get one summary line, not a warning each.
- **shims**: every roommates shim in `bin_dir` resolves to a live install.
- **services**: each installed service is enabled and running (a timer: scheduled), and runs a
  shim that exists.

```
$ roommates doctor
roommates 1.2.0 on linux (Linux 6.8.0, Python 3.12.3)
Claude Code: 2.1.0 (Claude Code)
config: ~/.config/roommates/config.toml parses

roommates  1.2.0, installed: ~/.claude/plugins/cache/roommates/roommates/1.2.0
  ok python: 3.12.3
  ok python3: /usr/bin/python3
  ok config: ~/.config/roommates/config.toml
  ok bin_dir: ~/.local/bin is on PATH
  warn config: browsr.cdp_port: no installed plugin reads it (a typo, or a plugin that isn't installed)
  ok shims: 6 in ~/.local/bin, all resolve to a live install
  ok service roommates-mem-watch.timer: installed, enabled, scheduled
...
```

It exits 1 if any check failed. `--json` gives the same report for scripts, `--plugin browser`
runs one plugin's checks.

## config

All plugins read one file, `~/.config/roommates/config.toml` (`$ROOMMATES_CONFIG` overrides the
path). Every key is optional.

```
roommates config init --dry-run     # show the file it would write
roommates config init               # write it; refuses if the file exists
roommates config init --force       # replace it; the old one is kept as config.toml.bak-<time>
roommates config show               # every key in effect, and whether it is a default
roommates config validate           # check it; exit 1 on errors
roommates config edit               # $VISUAL or $EDITOR, then validate
roommates config path               # print the path of the file in effect ($ROOMMATES_CONFIG or the default)
```

`init` stitches every installed plugin's `config.example.toml` together in a fixed order (core,
browser, guards, memory, dev, sessions, prompt-lint), under a header that explains the kill
switches and `ROOMMATES_DISABLE`. Two plugins can both document a table such as `[hooks]`; the
stitched file holds it once, with the second plugin's lines folded into it, so the result is
always valid TOML. It writes the file with mode 644, and an empty `secrets.env` with mode 600
if there is none, in `~/.config/roommates/` even when `$ROOMMATES_CONFIG` points elsewhere
(`$ROOMMATES_SECRETS` moves it). Database URLs go in `secrets.env`, never in the config.

`validate` parses the file with the same small parser the plugins use on Python 3.9, so a file
that only Python 3.11's `tomllib` can read (a multi-line string, say) is an error, not a surprise
on a Mac. It checks the type of every key a plugin documents (`limit = "four"` where the default
is `4`), and warns about keys no installed plugin reads. A key that belongs to a roommates
plugin you haven't installed isn't a typo, so those are summed up in one line instead of a
warning each:

```
$ roommates config validate
note not checked, [browser]: roommates-browser not installed; [dev], [test_pg]: roommates-dev not installed
warn memory.floor_gbb: no installed plugin reads it (a typo, or a plugin that isn't installed)
~/.config/roommates/config.toml: valid, 1 warning(s)
```

With only the core installed it says so once, and in a repo checkout suggests `--from-checkout`
to check the file against the checkout's plugins.

## link

**The gotcha.** Claude Code installs a plugin into a versioned folder,
`~/.claude/plugins/cache/roommates/roommates-memory/1.0.0/`, and the next update moves it to
`.../1.1.0/` and removes the old one. A systemd unit whose `ExecStart` points into the old folder
starts failing with `status=203/EXEC` the day after the update, and so does any alias in your
shell config. Inside a session the right folder's `bin/` is on PATH; outside a session nothing
is.

**What it does.** `roommates link` writes one small `sh` script per CLI into `[general] bin_dir`
(default `~/.local/bin`). When it runs, the shim reads `installed_plugins.json` to find the
plugin's current folder (falling back to the newest version in the cache) and execs the CLI from
there. Services always call the shim, so a plugin update needs no re-install.

```
$ roommates link
link  ~/.local/bin/mem-watch -> roommates-memory
link  ~/.local/bin/roommates -> roommates
link  ~/.local/bin/stop-idle-sessions -> roommates-memory
```

- It never overwrites a file it didn't write: shims carry a `# roommates-shim` header, and any
  other file of the same name is left alone and reported (exit 1).
- Running it again updates changed shims and removes the ones whose CLI is gone. It only
  manages a shim named after its own CLI: a copy under another name (`test-pg.bak`) or a link
  to one is left alone and mentioned.
- After you uninstall a plugin, its shims stop with a clear message and exit 127 instead of
  running a stale copy:
  `roommates shim: roommates-memory is not installed (...). Install it with: claude plugin install roommates-memory@roommates, or remove the shims with: roommates link --remove`
- Shims made with `--plugin-dir` or `--from-checkout` point at that folder instead.
- It warns when `bin_dir` isn't on your PATH and prints the `export PATH=...` line to add.

## services

Plugins describe their background jobs in `services/*.json`: a **daemon** that is kept running
(the shared browser MCP server) or a **timer** that runs every N seconds (`mem-watch`, the
worktree sweep). Nothing is installed unless you name it.

```json
{"name": "roommates-mem-watch", "description": "Check memory every minute",
 "command": ["mem-watch"], "kind": "timer", "interval_seconds": 60,
 "platforms": ["linux", "wsl", "macos"]}
```

`name` is `roommates-<word>`, `command[0]` is a CLI in the plugin's `bin/`, a timer needs
`interval_seconds`, and `instances_from` (below) is optional. Any other key is an error, not
something quietly ignored: a setting the core doesn't apply shouldn't look as if it does. The
tests load every plugin's real `services/*.json` through this loader, so a spec the core would
reject fails CI.

```
roommates services list
roommates services install mem-watch --dry-run      # the exact files and commands
roommates services install mem-watch worktree-sweep
roommates services status
roommates services uninstall mem-watch
```

**Linux and WSL** get systemd user units in `~/.config/systemd/user/`, followed by
`systemctl --user daemon-reload` and `enable --now`. A daemon gets `Restart=always` and
`RestartSec=2` (and gives up after 10 failed starts in a minute, so a broken one doesn't spin
forever); a timer gets a `.timer` unit that first fires a minute after it starts and then every
`interval_seconds`. Logs go to the journal: `journalctl --user -u roommates-mem-watch`. Every
unit's `ExecStart` is the shim's absolute path, and its `PATH` is the one you ran `install` from,
minus the versioned plugin folders.

A service with `instances_from` runs once per entry of a config array. The dev plugin's Postgres
MCP server uses `"instances_from": "dev.databases"`, so with two `[[dev.databases]]` entries named
`app-dev` and `app-test`, install writes one template unit, `roommates-pg-mcp@.service`, and
enables `roommates-pg-mcp@app-dev.service` and `roommates-pg-mcp@app-test.service`. Remove an
entry from the config, run `install` again, and its instance is disabled.

**WSL** needs systemd turned on, which it isn't by default on older setups. `install` checks and,
when it's off, says how: add `[boot]` / `systemd=true` to `/etc/wsl.conf` (needs sudo), then
`wsl.exe --shutdown` from Windows and reopen the distro.

**macOS** gets launchd agents in `~/Library/LaunchAgents/`, labelled with the service name
minus its `roommates-` prefix: `dev.roommates.mem-watch.plist`, and one per instance,
`dev.roommates.pg-mcp.app-dev.plist` (`KeepAlive` for daemons, `StartInterval` for timers),
loaded with `launchctl bootstrap gui/$UID`. Their output goes to
`~/.cache/roommates/<label without dev.roommates.>.log`, e.g. `mem-watch.log`.

Re-running `install` only rewrites files that changed, and only restarts units whose file
changed and that were running.

## Uninstall everything

Stop what is running first, while the CLIs are still there:

- **The dedicated Chrome.** Close its windows. From a shell on Linux or macOS,
  `pkill -f '[r]oommates/chrome-profile'` stops it (the brackets keep `pkill` from matching its
  own shell; with your own `[browser] profile_dir`, match that path instead). On WSL2 it is
  Windows Chrome, so close it on the Windows side (with `wsl_use_linux_chrome = true` it is a
  Linux Chrome, and the `pkill` works).
- **The shared browser server.** `services uninstall` below stops the service; a `browser-mcp`
  you started in a terminal stops with Ctrl-C.
- **Test databases and dev servers**: `test-pg stop --all` and `dev-server stop --all`.

Then remove everything, in this order:

```
roommates services uninstall --all    # every unit or agent roommates installed, even for removed plugins
roommates link --remove               # every roommates shim in bin_dir, nothing else
claude mcp remove --scope user app-dev   # each entry you added with `pg-mcp add-to-claude`
uv tool uninstall postgres-mcp        # if `pg-mcp install` installed it
claude plugin uninstall roommates-browser@roommates    # and so on for each plugin, the core last
claude plugin marketplace remove roommates
rm -r ~/.config/roommates             # the config and secrets.env, if you won't need them again
rm -r ~/.local/state/roommates ~/.cache/roommates ~/.local/share/roommates
```

`services uninstall --all` finds what to remove from the files on disk (units marked
`# roommates-service`, agents labelled `dev.roommates.*`), so it works after the plugins that
offered them are gone. Do it before `link --remove`, while the shims still exist to stop cleanly,
and both before uninstalling the core plugin, which takes the `roommates` command with it.

What each folder holds (each moves with its `XDG_*_HOME` variable):

| Folder | What's in it |
|---|---|
| `~/.config/roommates/` | `config.toml`, `secrets.env` (database URLs), `config.toml.bak-*` |
| `~/.local/state/roommates/` | leases (browser windows, dev servers, memory bookings), handoff prompts, `worktree-move` backups, the pill positions, `mem-watch` and hook state |
| `~/.cache/roommates/` | logs: `hooks.log`, dev-server and Chrome logs, launchd service logs, Playwright's output |
| `~/.local/share/roommates/` | the dedicated Chrome profile (`chrome-profile/`, which may hold logins you made in it) and the pinned `@playwright/mcp` (`playwright-mcp/`) |
| `%LOCALAPPDATA%\roommates\` (WSL2, on Windows) | the Windows Chrome profile; delete it from Windows |

Outside those folders roommates writes only what the steps above remove: shims in `bin_dir`,
unit files in `~/.config/systemd/user/` or agents in `~/Library/LaunchAgents/`, `postgres-mcp` in
uv's tool folder, and Docker containers named `roommates-test-pg-*`. Paths you chose yourself
(`$ROOMMATES_CONFIG`, `[browser] profile_dir` or `mcp_dir`) need removing too, and if you
installed the earlyoom template, undo that by hand.

## What is untested

- **macOS**: the launchd agents are only tested against a fake `launchctl` (the plist content
  and the commands are checked, and CI runs the tests on macOS), never loaded on a real Mac.
- **systemd**: the unit files and the `systemctl` command sequence are checked in tests against a
  fake `systemctl`. On WSL2 I have also run a real install of the browser daemon and three
  timers: units written, enabled, and the timers firing on schedule.
- **WSL without systemd** is tested by faking the check, not on a distro with systemd off.
