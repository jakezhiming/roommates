# roommates-dev

Dev servers, test databases and database access for several Claude Code sessions on one machine.
Three CLIs, no hooks:

- `dev-server` runs local dev servers so every session can see who runs what on which port.
- `test-pg` gives each session its own throwaway Postgres, in RAM.
- `pg-mcp` runs one shared Postgres MCP server per database, instead of one per session.

Nothing here changes how a session behaves on its own. The plugin's `dev-servers` skill tells
agents to use these tools; if they don't, nothing breaks, you just lose the bookkeeping.

## Install and config

```
/plugin install roommates-dev@roommates
```

The plugin's `bin/` is on the Bash tool's PATH while it is enabled. Outside a session (your own
terminal, a service), run `roommates link` from the core plugin to get stable shims in
`~/.local/bin`.

`python3 doctor.py` in the plugin folder (or `roommates doctor`) checks the pieces: Python, Docker
or Podman, how port owners can be found, postgres-mcp and `uv` when you have databases
configured, each database's secret, and whether each shared server answers.

Every setting is optional. They live in `~/.config/roommates/config.toml`; the full list with
defaults is in [`plugins/roommates-dev/config.example.toml`](../../plugins/roommates-dev/config.example.toml):

```toml
[dev]
watch_ports = [3000, 5173, 8000, 8080]

[dev.test_pg]
image = "postgres:17-alpine"     # "pgvector/pgvector:pg17" if you need the vector extension
memory = "1g"

[[dev.databases]]
name = "app-dev"
port = 18520
url_env = "APP_DEV_DATABASE_URL"  # a line in ~/.config/roommates/secrets.env
access = "restricted"
```

Per-project settings go in `.roommates.toml` at the repo root, so they travel with the repo:

```toml
[dev_server.web]
cmd = ["npm", "run", "dev"]
port = 3000
cwd = "apps/web"
env_files = [".env.local"]

[dev_server.api]
cmd = "uv run uvicorn app.main:app --port $PORT"
port = 8001

[test_pg]
migrate = "npm run db:migrate"
db = "app_test"
```

## dev-server

**The gotcha.** Session A runs `npm run dev` in its worktree and gets port 3000. Session B, on
another branch, runs `npm run dev` too. Depending on the framework, B either fails with
`EADDRINUSE`, or quietly takes 3001 while B's tests still open `http://localhost:3000`, which is
A's server on A's branch. B reports that its change works. It tested someone else's code.

With `dev-server`, B gets told instead:

```
$ dev-server run web --port 3000 -- npm run dev
dev-server: port 3000 is taken by dev-server 'web' from session 4f2a91c0, cwd ~/code/my-project/.claude/worktrees/checkout-flow; stop it with `dev-server stop web` from that session. Pick another port with --port.
```

Exit code 3. If the port belongs to something `dev-server` didn't start (usually a server you
started by hand), it names the process instead: `pid 48213 (node .../next dev), cwd ~/code/my-project: not started by dev-server (likely started by hand)`.

**How it works.**

- `dev-server run NAME [--port N] [--cwd DIR] [--env K=V]... [--env-file F]... -- CMD...` starts
  CMD in its own process group and stays in the foreground until it exits. In Claude Code you run
  it with the Bash tool's `run_in_background`, so the session gets its output and is woken when it
  stops. With `[dev_server.NAME]` in `.roommates.toml`, `dev-server run web` is enough.
- The server writes its output straight to `~/.cache/roommates/dev-servers/NAME-PORT.log`, and
  `run` echoes that file. If `run` itself is killed, the server keeps running and stays tracked.
- `PORT` is set from `--port` unless `--env PORT=...` says otherwise. Env files load first, then
  `--env`. `--env` pairs are recorded and shown by `ls` (so you can see which backend a server
  was pointed at); `--env-file` values are never recorded. Don't put secrets in `--env`.
- Each server is a lease under `~/.local/state/roommates/dev-servers/`: session, pid, process
  group, port, cwd, command, log. It is removed when the server exits; a crashed runner's entry
  is cleaned up by the next `ls`, `run` or `stop` once the server is gone.
- Port owners come from `/proc/net/tcp` on Linux and WSL, `lsof` elsewhere. A socket this user
  can't map to a process (another user's, a container's proxy, the Windows side of WSL) is
  reported as such.

**Agent markers.** The server's environment drops `CLAUDECODE`, `CLAUDE_CODE_*`, `CLAUDE_PID`
and `AI_AGENT`. Some tools change behaviour when they see an agent: at least one popular
framework's dev server writes an agent-rules block into the repo's `AGENTS.md` when it detects
one, which then shows up as an unrelated change in the session's diff. Change the list with
`[dev] strip_env`; `strip_env = []` keeps everything.

**The other commands.**

```
dev-server ls                 # every session's servers (* = yours), plus untracked listeners
dev-server wait 3000          # until http://localhost:3000 answers (any status); --tcp, --timeout
dev-server logs web -n 100
dev-server stop web           # this session's 'web'; no NAME stops all of this session's
dev-server stop --cwd ~/code/my-project/.claude/worktrees/checkout-flow   # any session, before removing a worktree
dev-server stop --all --dry-run
```

`ls` also lists listeners on `[dev] watch_ports` that nothing here started, marked untracked.
`stop` never touches those, whatever you pass it: it only signals process groups it has a lease
for, and only if the group's leader is still the process it started (pid and start time). Stop
sends SIGTERM to the group, waits `[dev] stop_grace_seconds` (10), then SIGKILL.

Outside Claude Code there's no session id, so every plain terminal shares the same session key.
A bare `dev-server stop` there could stop servers you started in another terminal, so it is
refused (exit 2) with a list of the servers started outside a session. Name them
(`dev-server stop web`), or use `--cwd DIR` or `--all`. Inside a session, a bare `stop` stops
that session's servers as before.

`run` and `stop` take `--dry-run`. Exit codes are in `dev-server --help`.

**Turning it off.** There's nothing running in the background. Stop using the command, or
disable the plugin.

## test-pg

**The gotcha.** Two sessions run their test suites against the same local Postgres. Session A's
tests truncate a table while session B's are halfway through using it, and B fails with an error
that has nothing to do with B's change. Or a session asked to dry-run a data fix points it at the
only database it knows about, which is the one you use.

**How it works.** `test-pg start` gives the session its own container:

```
$ test-pg start --migrate "npm run db:migrate"
test-pg: starting roommates-test-pg-4f2a91c0 (postgres:17-alpine) on 127.0.0.1:55400
test-pg: migrating: npm run db:migrate (in ~/code/my-project/.claude/worktrees/checkout-flow)
test-pg: ready. Stop it with: test-pg stop
DSN=postgresql://postgres:postgres@127.0.0.1:55400/test
```

- Docker or Podman (`[dev.test_pg] engine`, default: whichever is installed, Docker first).
- The data directory is tmpfs, so nothing touches disk and `stop` leaves nothing behind. The
  container has a memory cap (`memory = "1g"`, or `[test_pg] memory` in the project's
  `.roommates.toml`), and the tmpfs counts against it. Postgres runs with `fsync`,
  `synchronous_commit` and `full_page_writes` off: it's a test database. The WAL is kept small
  (`max_wal_size=128MB`): it sits in the same tmpfs, and Postgres' default 1 GB would take half
  of a 1 GB cap.
- The port comes from `port_min`..`port_max` (55400-55499), bound to 127.0.0.1 only, skipping
  ports in use and ports other test-pg containers hold. Port picking is serialised with a lock,
  so two sessions starting at once don't pick the same one.
- The user and password are `postgres`/`postgres`. That's fine for a server that only listens on
  127.0.0.1 and holds nothing you'd miss; don't copy it anywhere else.
- `start` reuses the session's container when it's running, creates the database (`--db`, else
  `[test_pg] db`, else `test`; `--fresh` drops it first), then runs the migration command from
  the project root with `DATABASE_URL`, `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD` and
  `PGDATABASE` set. That way the migrations of the branch you're on are the ones applied. If your
  migration tool loads a `.env` that overrides those variables, point it at the environment.
- Every `start` removes test-pg containers older than `max_age_hours` (12), and containers whose
  session has ended (each container is a lease on its session's process).
- Containers carry the label `roommates.test-pg` plus the session, port and creation time.
  `ls` and `stop --all` only ever see containers with that label.

```
test-pg dsn                   # the running database's URL: export DATABASE_URL=$(test-pg dsn)
test-pg ls                    # every session's containers
test-pg stop                  # this session's; --name N, or --all
test-pg start --name billing --db billing_test    # a second one, by name
```

`start` and `stop` take `--dry-run`, which prints the engine commands.

**When the database outgrows its memory cap.** The kernel kills a postgres process inside the
container. Postgres restarts, so the container keeps running, but every open connection drops and
the session sees `server closed the connection unexpectedly`, which looks like a bug in its own
code. The data, the WAL and `shared_buffers` all count against the cap, and Docker's default
swap allowance (as much again as the cap) fills up first. test-pg reads the container's kill count from its memory cgroup
(`memory.events` on cgroup v2, `memory.oom_control` on v1), one `exec` per running container:

```
$ test-pg ls
test-pg: a database outgrew its memory cap and postgres was killed; raise [dev.test_pg] memory (or [test_pg] memory in .roommates.toml), then test-pg stop and start again
NAME                               SESSION    PORT   DB           AGE    STATUS
roommates-test-pg-4f2a91c0         4f2a91c0*  55400  test         0.4    running, 1 killed for memory
```

`test-pg dsn` and a `test-pg start` that reuses the container say the same on stderr, and `start`
says so when it replaces a container that was stopped for memory. `ls --json` has `oom_kills`
(`null` when the cgroup can't be read) and `oom_killed` (the engine's flag). The cap is set when
the container is created, so after raising it, `test-pg stop` and start again. mem-watch (memory
module) names the test-pg container in its OOM log line and notification.

Outside Claude Code, every plain terminal shares one database (`roommates-test-pg-manual`), so a
bare `test-pg stop` there is refused (exit 2) with a list of the containers started outside a
session. Pass `--name N` (`--name manual` for that shared one) or `--all`.

**Turning it off.** Don't run it. `test-pg stop --all` removes every container it made.

## pg-mcp

**The gotcha.** You configure a Postgres MCP server for your dev database as a stdio server.
Every session starts its own copy, so six sessions mean six server processes and six connection
pools against that database, and the URL with its password sits in `~/.claude.json` and in each
process's command line, where `ps` shows it.

**How it works.** One server per database, shared by every session over HTTP on localhost:

- `pg-mcp serve NAME` runs [postgres-mcp](https://github.com/crystaldba/postgres-mcp) 0.3.0 for
  the `[[dev.databases]]` entry NAME, on `http://127.0.0.1:<port>/mcp`. Run it as a service:
  `services/pg-mcp.json` describes one daemon per configured database, which the core plugin's
  `roommates services install pg-mcp` turns into a systemd template unit with one instance per
  database (`roommates-pg-mcp@app-dev.service`) or one launchd agent per database
  (`dev.roommates.pg-mcp.app-dev`).
- Each session connects with `claude mcp add --transport http --scope user app-dev
  http://127.0.0.1:18520/mcp`. `pg-mcp add-to-claude app-dev` prints that command; it doesn't run
  it.
- The URL is read from `~/.config/roommates/secrets.env` (keep it `chmod 600`; `doctor` warns
  otherwise) by the variable named in `url_env`, and reaches the server in its environment. It
  never appears in argv, in `pg-mcp`'s output or in `--dry-run`.
- `access = "restricted"` (the default) uses postgres-mcp's restricted mode: every statement is
  parsed and checked against an allow-list and runs in a read-only transaction. On top of that the
  connection is read-only by default and has a server-side `statement_timeout` (30 s, set with
  `statement_timeout_ms`), so a slow query doesn't keep running after the client gives up.
  `access = "unrestricted"` allows writes, with whatever grants the URL's role has.
- The HTTP server is stateless: no MCP session lives in it, so restarting it doesn't strand the
  clients. It only accepts requests whose `Host` and `Origin` are localhost, so a web page you
  visit can't reach it through DNS rebinding. Anything else gets `421 Invalid Host header`.

The service sets no OOM priority. A draft of the spec asked for `oom_score_adjust = 100`, which
the core never applied. I dropped it rather than teach the core to: recent systemd already runs
user units at its `DefaultOOMScoreAdjust`, 200 here (`systemctl --user show -p
DefaultOOMScoreAdjust`), so 100 would have made the server a *less* likely pick, and a user unit
can't go below its manager's own value (100 for `user@.service`). launchd has no equivalent. The
server is small and restarts on its own, so the kernel's usual pick, the biggest process, is the
right one.

postgres-mcp 0.3.0, the latest release, only speaks stdio and the deprecated SSE transport, has a
fixed pool of 5 connections, and rejects every `EXPLAIN ANALYZE` in restricted mode. A small
launcher, [`mcp/pg_mcp_launcher.py`](../../plugins/roommates-dev/mcp/pg_mcp_launcher.py), runs
inside postgres-mcp's own environment and adds the HTTP transport, the pool size (`pool_max`,
default 10) and `EXPLAIN ANALYZE` of a plain `SELECT` (anything else under `EXPLAIN ANALYZE` is
still rejected, and the `SELECT` passes every other restricted check). Upstream's main branch has
since gained a streamable HTTP transport; when it ships in a release, the launcher can shrink.

**Install.** `pg-mcp install` runs:

```
uv tool install postgres-mcp==0.3.0 --with mcp==1.30.0 --overrides .../postgres-mcp-overrides.txt
```

The override is needed because postgres-mcp 0.3.0 pins `pglast==7.2.0`, which PyPI no longer
serves, so a plain install of the release fails to resolve. The override uses pglast 7.25 (the
same 7.x series upstream's main branch now requires). The MCP SDK is pinned below 2.0 because
0.3.0 imports a module the 2.x SDK renamed.

```
pg-mcp ls                     # name, port, access, up or down, whether the secret is set
pg-mcp serve app-dev --dry-run
```

**Turning it off.** Remove its service (see `roommates services --help`) and the `claude mcp`
entry. Nothing else runs.

## What is tested, and what isn't

- `tests/dev/` covers every command of the three CLIs on Linux (WSL2) with Python 3.9 and 3.12:
  `dev-server` with real child processes on free ports (port refusal naming the owner, `stop
  --cwd`, environment stripping, cleanup when the server or its runner dies, never stopping an
  untracked process); `test-pg` against a fake engine; `pg-mcp` config and secret handling with
  a fake interpreter.
- With Docker available, an integration test starts a real test-pg container (checks the tmpfs
  mount, the memory cap, the WAL setting, the memory-kill count, the 127.0.0.1 binding, the
  migration and reuse), installs postgres-mcp
  into a temporary uv tool dir, serves it with `pg-mcp serve` in restricted mode, and over HTTP
  runs a `SELECT`, has an `INSERT` and an `EXPLAIN ANALYZE DELETE` refused, runs an
  `EXPLAIN ANALYZE SELECT`, and gets `421` for a foreign `Host` header. In CI the container half
  runs on Linux; the `pg-mcp` half needs `uv`, which CI doesn't install, so it skips there.
  macOS CI has no Docker, so both skip.
- Not run anywhere yet: Podman (the commands are Docker-compatible, but untested), macOS (port
  owners there come from `lsof`, which no test has exercised), and the generated services. The
  memory-kill count was checked by hand on Docker 28 with cgroup v2 (WSL2); the cgroup v1 file
  and Podman are only covered by the fake engine.
