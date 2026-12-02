# 3. Day to day

Recipes for the settings you'll reach for once roommates runs under your real work. Every
setting lives in `~/.config/roommates/config.toml`; `roommates config edit` opens it in your
editor and validates it when you close it, and `roommates config show` prints what's in effect.

## Add a database to the shared Postgres MCP server

One server per database, shared by every session, read-only by default. Add an entry:

```toml
[[dev.databases]]
name = "app-dev"
port = 18520
url_env = "APP_DEV_DATABASE_URL"
access = "restricted"        # read-only, checked SQL; "unrestricted" allows writes
```

Put the URL in `~/.config/roommates/secrets.env`, never in the config:

```sh
echo 'APP_DEV_DATABASE_URL=postgresql://reader:...@localhost:5432/app' >> ~/.config/roommates/secrets.env
chmod 600 ~/.config/roommates/secrets.env
```

Then install postgres-mcp once, run the server as a service, and register it with Claude Code:

```sh
pg-mcp install
roommates services install pg-mcp       # or run `pg-mcp serve app-dev` in a terminal
pg-mcp add-to-claude app-dev            # prints a `claude mcp add ...` command; run it once
pg-mcp ls                               # up or down, and whether the secret is set
```

More in [dev: pg-mcp](../modules/dev.md#pg-mcp).

## Write a write-guard rule

The write guard asks you (or denies) before commands that match your rules, even in
bypass-permissions mode. It's off until you turn it on:

```toml
[hooks]
write-guard = true

[[guards.write.rules]]
match = '\bgit\s+push\b[^;&|\n]*\b(main|master)\b'
decision = "ask"
reason = "pushes to the default branch"

[[guards.write.rules]]
match = '\bnpm\s+publish\b'
unless = '--dry-run'
decision = "ask"
reason = "publishes a package"
```

`match` is a Python regex over the command text, heredocs and files fed to stdin included.
`deny` beats `ask`. With the guard on, try a command against your rules without running it (no
output means no rule matched):

```sh
echo '{"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}' \
  | python3 <plugin dir>/hooks/write_rules.py
```

`roommates doctor --plugin guards` compiles every rule and names the broken one. Once on, the
guard fails closed: a bad rule makes it ask on every command until you fix it. The plugin's
[`config.example.toml`](../../plugins/roommates-guards/config.example.toml) has more examples to
start from. More in [guards: write-guard](../modules/guards.md#write-guard).

## Tune the memory thresholds

By default the thresholds scale with your RAM. `roommates doctor --plugin memory` prints what
they came to on your machine, and `mem-watch --status` shows headroom and the biggest users. To
pin them, or to correct what a heavy command is expected to cost:

```toml
[memory]
floor_gb = 3.0          # RAM a heavy command must leave available
jest_max_workers = 2    # the worker cap added to jest and vitest
max_parallel = 4        # interpreters one command may start at once

[memory.costs]
build = 6.0             # your build really uses 6 GB

[[memory.heavy]]        # a heavy command the built-in rules don't know
name = "make-e2e"
match = '^make\s+e2e\b'
cost_gb = 3.0
```

To measure a cost, watch `MemAvailable` in `/proc/meminfo` (or `mem-watch --status`) drop while
the command runs. More in [memory](../modules/memory.md#thresholds-scale-with-your-ram).

## Set the worktree roots

`worktree-sweep` does nothing until you tell it where your repos live:

```toml
[sessions]
worktree_roots = ["~/code"]
sweep_min_age_minutes = 60
```

It looks at repos at or directly under each root, and only at worktrees under
`.claude/worktrees/`. Check what it would do, then let the timer run it every 30 minutes:

```sh
worktree-sweep --dry-run
roommates services install worktree-sweep
```

If a worktree holds an ignored file you can't recreate, `git worktree lock` it and the sweep
leaves it alone. More in [sessions: worktree-sweep](../modules/sessions.md#worktree-sweep).

## Run prompt-budget in CI

`prompt-budget` exits 1 when a CLAUDE.md, rule or skill description in the repo is over budget.
It's stdlib Python with no model calls, so it runs anywhere. A GitHub Actions step:

```yaml
- uses: actions/checkout@v4
- name: Prompt budget
  run: |
    git clone --depth 1 https://github.com/jakezhiming/roommates /tmp/roommates
    python3 /tmp/roommates/plugins/roommates-prompt-lint/bin/prompt-budget --quiet .
```

On a CI runner there's no `~/.claude`, so only the repo's own files count. `--strict` makes the
lint warnings fail too. More in [prompt-lint](../modules/prompt-lint.md).

## Turn a hook off for one session

```sh
ROOMMATES_DISABLE=heavy-cmd-guard claude
ROOMMATES_DISABLE=heavy-cmd-guard,context-nudge claude
ROOMMATES_DISABLE=all claude
```

The hook names: `self-match-guard`, `agent-model-nudge`, `write-guard`, `context-nudge`,
`heavy-cmd-guard`, `browser-session-end`. For good, set the name to `false` under `[hooks]`.
One rule of the memory hook can go on its own: `[memory] cap_workers`, `deny_fanout` or
`hold_heavy = false`.

Next: [Troubleshooting](04-troubleshooting.md).
