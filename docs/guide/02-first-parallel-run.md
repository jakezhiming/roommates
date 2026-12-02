# 2. A first parallel run

Three sessions work on Demo Shop at once: each shared resource handed out, one collision
refused, everything cleaned up. Allow about 30 minutes. Outputs are shortened.

## Set up the project

Make Demo Shop a repo of its own, and tell `dev-server` how to start it:

```sh
git clone https://github.com/jakezhiming/roommates /tmp/roommates
mkdir -p ~/code
cp -r /tmp/roommates/examples/demo-app ~/code/demo-shop
cd ~/code/demo-shop
printf '[dev_server.shop]\ncmd = ["python3", "server.py"]\nport = 8765\n' > .roommates.toml
git init -q && git add . && git commit -qm "Demo Shop"
```

Open three terminals in `~/code/demo-shop` and run `claude -w checkout`, `claude -w reports`
and `claude -w orders`, one in each: `-w NAME` starts the session in its own worktree,
`.claude/worktrees/NAME`, on a new branch. Give each a title with `/rename` (`demo: checkout
flow`, `demo: reports`, `demo: orders`); the browser shows it on the session's window.

## Dev servers: one each, no silent sharing

In session 1, ask: *Start the shop with dev-server.* The agent runs it in the background:

```
$ dev-server run shop
dev-server: shop pid 48213 port 8765 cwd ~/code/demo-shop/.claude/worktrees/checkout
Demo Shop running at http://127.0.0.1:8765/
```

Ask session 2 the same. Port 8765 is taken, so instead of testing session 1's branch it is told
whose server it is, and exits 3:

```
$ dev-server run shop
dev-server: port 8765 is taken by dev-server 'shop' from session 4f2a91c0, cwd ~/code/demo-shop/.claude/worktrees/checkout; stop it with `dev-server stop shop` from that session. Pick another port with --port.
$ dev-server run shop --port 8766
```

Any session can see who runs what (`*` marks its own):

```
$ dev-server ls
NAME           PORT   SESSION    UPTIME  CWD
shop           8765   4f2a91c0   2m      ~/code/demo-shop/.claude/worktrees/checkout
shop           8766   b71c0d22*  5s      ~/code/demo-shop/.claude/worktrees/reports
```

## The shared browser: a window each, and you can take one

Check Chrome is up (`browser-up status`), then ask session 1: *In the shared browser, add two
products to the cart on http://localhost:8765 and check the cart total.* The `browser` skill has
the agent lock a window first:

```
$ browser-lock lock
locked: opened a new window for demo: checkout flow [4f2a91c0].
Before any other browser call: browser_tabs list, then browser_tabs select the tab titled 'roommates: demo: checkout flow [4f2a91c0]'. Never act after a failed select.
$ browser-lock say "Adding two products to the cart"
```

Ask session 2: *Open http://localhost:8766/reports in the shared browser and check that all 50
rows load.* It gets a second window. The reports page fills in waves (4 rows, then 50); a good
run waits for `#report[data-state="complete"]` rather than the first row.

What you see: two windows, each with a thin orange frame, a pill at the top with the session's
title and its current step ("Claude: Adding two products to the cart"), and an orange cursor
gliding to each click. Now click inside session 2's window. Nothing happens on the page; the pill
flashes yellow with "Take control to use it". Click **Take control**: the window is yours, and
the agent's next `browser-lock lock` refuses until you click **Hand back**. Meanwhile session 1
carries on in its own window, untouched.

```
$ browser-lock leases
demo: checkout flow [4f2a91c0] locked since 14:05, step: Adding two products to the cart
demo: reports [b71c0d22] unlocked (human has it) since 14:07, step: Waiting for all 50 rows (this session)
```

## A database of its own

Demo Shop keeps its cart in the browser and has no database, so this step only shows the shape.
Ask session 3: *Start a test database and check you can connect to it.*

```
$ test-pg start
test-pg: starting roommates-test-pg-9c1d2e3f (postgres:17-alpine) on 127.0.0.1:55400
test-pg: ready. Stop it with: test-pg stop
DSN=postgresql://postgres:postgres@127.0.0.1:55400/test
$ psql "$(test-pg dsn)" -c 'select 1'
```

The `psql` line needs the Postgres client (`postgresql-client` on Debian and Ubuntu, `libpq` on
Homebrew); without it, `test-pg ls` shows the container running. The database lives in RAM,
listens on 127.0.0.1 only, and no other session's tests can touch it. In a real
project, `--migrate "npm run db:migrate"` applies this branch's migrations first.

## The memory guard

Demo Shop has no JavaScript tests, so this is what you'd see in a project that has them. An
uncapped `npx jest src/cart.test.ts` is rewritten to `npx jest --maxWorkers=4 src/cart.test.ts`
before it starts, and the agent is told why. A heavy command (a build, a type check, another dev
server) that doesn't fit in the RAM left is held for up to 100 s and runs as soon as it fits. If
it still doesn't fit, it's denied with the numbers, and the agent is told to do other work or
stop a server of its own, never to ask you to approve it:

```
Memory guard: waited 100 s and `npm run build` still doesn't fit. It needs ~4.0 GB (build); RAM available is 5.1 GB, so it would leave 1.1 GB, under the 2.9 GB floor. Nothing ran. ...
```

## Hand off a long session

Past 250k tokens of context, and every 100k after, the `context-nudge` hook reminds the agent to
offer a handoff when your next message starts something new. To see it today, set
`first_tokens = 20000` under `[guards.context]` for a while.

When you want a fresh start, type `/roommates-sessions:handoff fix the cart rounding`. The agent
writes a short prompt from what it already knows and saves it:

```
saved: ~/.local/state/roommates/handoffs/2026-12-02-fix-the-cart-rounding.md
clipboard: copied with wl-copy
```

Start the next session from it with `claude "$(cat <that path>)"`. If you come back tomorrow
instead, `/roommates-sessions:pickup checkout flow` in a new session reads a short digest of the
old one (not its whole transcript), checks its worktree is still there, and carries on.

## Clean up

Ask each session to clean up: `dev-server stop` (its servers), `browser-lock stop` (closes its
window, frees the lease), `test-pg stop` (removes its container). If a session crashed instead,
the next `browser-lock lock` from any session closes its window, and the next `test-pg start`
removes its container. Before removing a worktree, stop anything still running in it:

```
dev-server stop --cwd ~/code/demo-shop/.claude/worktrees/checkout
git worktree remove .claude/worktrees/checkout
```

`worktree-sweep` removes the worktrees that can't lose anything. Try it:

```
$ worktree-sweep --dry-run --root ~/code
keep demo-shop/.claude/worktrees/orders: HEAD is not on any remote branch (unpushed commits)
```

Demo Shop has no remote, so the sweep keeps them all: it only removes a worktree whose commits
are pushed, with nothing uncommitted, nothing using it and nothing changed for an hour.

Next: [Day to day](03-day-to-day.md).
