---
name: dev-servers
description: How to run a local dev server, a test database or a database query when other Claude Code sessions share this machine. Use before starting any dev server (npm run dev, uvicorn, vite...), before pointing tests or a dry-run write at a Postgres database, and before removing a worktree that may still have a server running in it.
---

# Dev servers and databases on a shared machine

Other sessions run on this machine too. A port that looks free may belong to one of them, and a
local database may hold another session's test data. Use these tools instead of starting things
by hand.

## Dev servers: `dev-server`

1. See what already runs: `dev-server ls`. Entries marked `*` are yours. "untracked" ports were
   started by hand, usually by the human: never stop or reuse them.
2. Start yours in the background (Bash tool with `run_in_background: true`):
   `dev-server run web --port 3001 -- npm run dev`
   If the project has `[dev_server.web]` in `.roommates.toml`, `dev-server run web` is enough.
   Exit code 3 means the port is taken; the message says by whom. Pick another port and pass it
   on (`--port 3002`); don't stop the other server.
3. Wait for it, then use it: `dev-server wait 3001`.
4. Read its output with `dev-server logs web -n 100`.
5. Stop yours when done: `dev-server stop web`. Before removing a worktree:
   `dev-server stop --cwd <worktree path>`.

Never pass secrets with `--env` (they show in `dev-server ls`); use `--env-file`.

## Test database: `test-pg`

`test-pg start` gives this session its own throwaway Postgres in RAM and prints `DSN=...` on
its last line. Add `--migrate "<cmd>"` (or set `[test_pg] migrate` in `.roommates.toml`) to apply
this branch's migrations. Point tests and dry-run writes at that DSN, never at a shared local
database. `test-pg stop` when done.

## Querying a shared database: the `pg-mcp` servers

Databases configured for `pg-mcp` are already served over HTTP, one server for every session.
`pg-mcp ls` lists them. If one you need is missing from your MCP tools, print the command with
`pg-mcp add-to-claude <name>` and give it to the human to run; don't start a private copy.
