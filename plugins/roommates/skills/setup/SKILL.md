---
name: setup
description: Set up roommates once after installing its plugins, asking before every change. Checks the platform and dependencies, writes the commented config, links the CLIs into ~/.local/bin, and installs the background services the user picks. Use on "/roommates:setup", "set up roommates", "configure roommates", or when roommates doctor reports a missing config, shims or services.
---

# roommates setup

Walk the user through setting up the roommates plugins they installed. Each step shows what it
would do, then asks. **Never write a file, link a CLI or install a service without a yes.** Never
install system packages yourself: say what is missing and the command to install it.

Ask with `AskUserQuestion` when you have it, otherwise ask in plain text and wait for the answer.
Keep each message short.

## How to run the CLI

The plugin's `bin/` is on PATH inside a session, so `roommates ...` should work. If it doesn't
(`command not found`), use the full path instead:

```sh
python3 "${CLAUDE_PLUGIN_ROOT}/bin/roommates" doctor --json
```

## 1. See what is installed

Run `roommates doctor --json`. From it, tell the user in two or three lines: the platform, which
roommates plugins are installed (the `plugins` list), and whether a config file exists
(`config.exists`). If only the core `roommates` plugin is there, say that the other plugins are
installed with `/plugin install roommates-<name>@roommates` (browser, guards, memory, dev,
sessions, prompt-lint), and ask whether to carry on with just the core.

## 2. Dependencies

List every `fail` and `warn` check from step 1, grouped by plugin, each with its fix in one line
(for example "Node 22+ is missing: install it from nodejs.org or with your package manager";
"Docker isn't running: start Docker Desktop"). Don't run installers. If a `fail` blocks a later
step (no `python3` on PATH breaks the shims), say so.

## 3. Config

Run `roommates config init --dry-run` and tell the user what the file will hold (which plugins'
sections, all values at their defaults). If `config.exists` was true, say the file already
exists and ask whether to keep it (skip ahead) or replace it with `--force` (the old one is
backed up).

Then ask only the questions that apply to the installed plugins, at most four, in one batch:

- **roommates-sessions**: which folders hold the repos whose agent worktrees the sweep may
  clean up (`[sessions] worktree_roots`, e.g. `~/code`). The sweep only removes worktrees that
  are clean, pushed and quiet, but only folders listed here are touched.
- **roommates-guards**: turn on the write guard (`[hooks] write-guard = true`)? It asks before
  commands that match the user's own rules (pushes to main, `terraform apply`...). It is off by
  default and has no rules until they add some.
- **roommates-browser**: which Chrome to drive (`[browser] chrome`): leave it empty to
  auto-detect, or give a path. On WSL, auto-detect picks Windows Chrome.
- **roommates-dev**: databases for the shared Postgres MCP server. Ask for each one's **name**
  (e.g. `app-dev`) and the **name of the environment variable** that will hold its URL
  (e.g. `APP_DEV_DATABASE_URL`). **Never ask for the URL itself, and if the user pastes one,
  don't repeat it or write it anywhere.** Tell them to put `NAME=url` lines in
  `~/.config/roommates/secrets.env` themselves (it is created with mode 600).

Once they say yes, run `roommates config init` (with `--force` only if they chose to replace),
then edit the answers into the file it wrote (`roommates config path`) with the Edit tool,
uncommenting the matching keys, and run `roommates config validate`. Fix anything it reports.

## 4. Link the CLIs

Explain in one line: services and the user's own terminal can't see the plugins' versioned
folders, so `roommates link` writes small shims into `~/.local/bin` that always find the current
install. Run `roommates link --dry-run`, show the list, ask, then run `roommates link`. If it
says the folder isn't on PATH, show the `export PATH=...` line it printed and say where it goes
(`~/.bashrc`, `~/.zshrc`). If it skipped a file that isn't a roommates shim, tell the user which
one and leave it alone.

## 5. Services

Run `roommates services list`. For each service, say in one line what it does and how often it
runs. Ask which ones to install (none is a fine answer). For the chosen ones run
`roommates services install <names> --dry-run`, show the unit files and commands it prints, ask,
then run it without `--dry-run`.

If the dry run ends with a note that systemd isn't running, don't run the install. In WSL, relay
its steps (`/etc/wsl.conf`, `[boot]`, `systemd=true`, then `wsl.exe --shutdown`), say these need
sudo and a WSL restart; elsewhere, say the commands can run under their own init system or cron.
Then move on.

## 6. Check and finish

Run `roommates doctor` and report the summary line plus any `fail`. Then a short "what now",
only for what is installed:

- hooks (guards, memory) take effect in the next session you start;
- `/roommates-browser:browser` before driving the shared browser;
- `roommates doctor` any time something looks off; `roommates config edit` to change settings;
- `ROOMMATES_DISABLE=<hook-name>` (or `all`) turns hooks off for one session.
