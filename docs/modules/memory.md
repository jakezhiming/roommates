# Memory (`roommates-memory`)

Several Claude Code sessions on one laptop each think they have the whole machine. Each one
starts test runs, type checks, builds and dev servers as if nobody else were there, and memory is
the first thing to run out. This plugin keeps them from doing that:

- **heavy-cmd-guard**, a `PreToolUse` hook on every Bash and Monitor call: caps test-runner workers, denies
  process fan-outs, holds heavy commands until there is room, and books the memory they will use.
- **`mem-watch`**, run every minute by a timer: warns, stops idle sessions, and as a last resort
  stops the biggest job an agent started.
- **`stop-idle-sessions`**: stops Claude Code sessions that have sat idle, to give their memory
  back. The chats stay resumable.
- An **earlyoom** template (Linux only) as the backstop for everything else.

## Install and configure

```
/plugin install roommates-memory@roommates
roommates services install mem-watch stop-idle-sessions   # optional: the two timers
python3 <plugin dir>/doctor.py      # or `roommates doctor`
```

The hook works as soon as the plugin is enabled. Every setting is optional and lives under
`[memory]` in `~/.config/roommates/config.toml`; `plugins/roommates-memory/config.example.toml`
lists them all with their defaults. `doctor.py` prints the thresholds it resolved for your machine.

## Thresholds scale with your RAM

Four thresholds default to `"auto"`: a fraction of total RAM, kept between a minimum and a maximum.

| Setting | What it is | Auto rule | 8 GB | 16 GB | 32 GB | 128 GB |
|---|---|---|---|---|---|---|
| `floor_gb` | RAM a heavy command must leave available after its cost | 15%, 1.5 to 6 GB | 1.5 | 2.4 | 4.8 | 6.0 |
| `warn_gb` | mem-watch notifies under this headroom (RAM available + free swap) | 20%, 2 to 8 GB | 2.0 | 3.2 | 6.4 | 8.0 |
| `reap_gb` | mem-watch stops idle sessions under this headroom | 12%, 1.5 to 6 GB | 1.5 | 1.9 | 3.8 | 6.0 |
| `kill_gb` | mem-watch stops the biggest agent job under this much RAM, swap ignored | 6%, 1 to 2.5 GB | 1.0 | 1.0 | 1.9 | 2.5 |

Why these: the floor sits well above the kill line, so the hook holds new work long before
mem-watch has to stop anything. The minimums keep a small machine from running with no margin at
all, and the maximums keep a big one from refusing work while it still has gigabytes free.
They are a starting point, not a measurement; set a number in the config to override any of them.

**In a container**, `/proc/meminfo` shows the host's memory, not the container's limit, so on
Linux the guard also reads the cgroup memory limit (`/sys/fs/cgroup/memory.max`, or cgroup v1's
`memory.limit_in_bytes`) and uses the smaller: total RAM is the limit, and free RAM is at most
the limit minus what the container uses (not counting file cache the kernel can drop). In a
`--memory 4g` container on a 19.5 GB host, the thresholds are worked out for 4 GB. `doctor`'s
`memory source` line says when a limit is in effect. I've tested this against sample cgroup
files, not inside a real container.

## Rule: cap test-runner workers

**The gotcha.** jest and vitest start one worker per CPU core by default (cores minus one). On a
12-core laptop, three sessions that each run `npx jest` start 33 workers between them, each
loading the whole test environment. Nobody asked for that; it is just the default.

**What happens now.** The hook adds `--maxWorkers=4` (`jest_max_workers`) and tells Claude it
did:

```
npx jest src/cart.test.ts          ->  npx jest --maxWorkers=4 src/cart.test.ts
npm run test -- cart.test.ts       ->  npm run test -- --maxWorkers=4 cart.test.ts
yarn test                          ->  yarn test --maxWorkers=4
npx vitest run                     ->  npx vitest run --maxWorkers=4
```

It finds jest and vitest called directly, through `npx`/`yarn`/`pnpm`/`bunx`, behind wrappers
like `timeout 900` or `CI=1`, and through package scripts: for `npm test` it reads
`package.json` (following a `cd` earlier in the command) and only touches the script when it
runs jest or vitest, because the flag would break `node --test` or mocha. A run that is already
capped (`--maxWorkers`, `-w 2`, `--runInBand`, `-i`, `--no-file-parallelism`) is left alone.
vitest takes the same `--maxWorkers` flag (checked against the current vitest CLI docs); its
`-w` means watch, so it is not read as a cap.

Two forms are denied instead, because an edit there is not safe:

- the run sits inside `bash -c '...'`: the deny message gives the inner command with the flag;
- the package script chains commands (`"test": "jest && eslint ."`): an appended flag would land
  on `eslint`. The message says to run the runner directly.

The rewrite does not set a permission decision, so the edited command still goes through your
permission rules: a hook answering "allow" would auto-approve it and skip a prompt you may rely
on. In auto permission mode, which reviews the command Claude wrote and can refuse an edited
one, the hook denies with the exact command to run instead. The hook matches `Bash|Monitor`:
with a plain `Bash` matcher Claude Code still runs it for a command the Monitor tool starts,
but ignores the rewrite.

**Turn it off:** `cap_workers = false`.

## Rule: no process fan-outs

**The gotcha.** An agent that wants an eval to go faster writes

```
for i in 1 2 3 4 5 6; do ( uv run python eval.py --shard $i ) & done; wait
```

Six interpreters start at once, each loading its own copy of the data, in a session that is one
of several.

**What happens now.** One command that starts more than `max_parallel` (4) Python or Node
processes at the same time is denied:

```
Memory guard: this starts 6 Python/Node processes at once (limit 4). [...] Run one process with
its own concurrency setting, or at most 4 at a time (`xargs -P 4`, or batches of 4 with `wait`
between them).
```

It counts backgrounded `( ... ) &` in loops (`1 2 3`, `$(seq 1 8)`, `{1..6}`), `xargs -P N`,
and GNU `parallel -j N` (one job per core when `-j` is missing). Batches separated by `wait`
count separately, so four, `wait`, four more is allowed. A loop over a glob or a variable that
backgrounds interpreters can't be counted and is denied. A sequential loop is fine.

**Turn it off:** `deny_fanout = false`, or raise `max_parallel`.

## Rule: hold heavy commands until there is room

**The gotcha.** Two sessions look at the same 7 GB free and each starts a dev server that grows
to 3 GB once it compiles. Each check passed; together they leave 1 GB, and the next type check
pushes the machine into swap.

**What happens now.** Heavy commands have an expected cost, and the hook lets one run only if

```
RAM available - memory booked by other heavy commands - its cost >= floor_gb
```

When it doesn't fit, the hook re-checks every `poll_seconds` (3) for up to `wait_seconds` (100)
and lets it run as soon as it fits; Claude is told it waited. If it still doesn't fit, it
denies with the numbers and tells the agent to carry on with other work or stop a server of its
own, never to ask you to approve it. The hook never answers "ask": that would stall an
unattended session. The hook's timeout in `hooks.json` is 120 s, so a wait always ends in the
hook's own answer; if the hook were killed, Claude Code would run the command anyway.

Built-in rules and default costs, in GB:

| Rule | Matches | Cost |
|---|---|---|
| `js-tests` | jest, vitest | 0.5 + 0.4 per worker (2.1 at 4 workers) |
| `pytest` | pytest, `python -m pytest` | 1.5 |
| `e2e` | `playwright test`, `cypress run` | 2.5 |
| `typecheck` | tsc, tsgo, vue-tsc, mypy, pyright, `npm run typecheck` | 2.5 |
| `build` | `next build`, `vite build`, cargo, go build/test, `docker build`, webpack, `npm run build` | 4.0 |
| `dev-server` | `next dev`, `vite`, `npm run dev`/`start`, `dev-server run` | 3.0 |
| `test-script` | `npm test` that isn't jest or vitest | 2.0 |

These are conservative guesses, not measurements on your projects. Measure yours (watch
`MemAvailable` drop while the command runs) and set them in `[memory.costs]`, or add your own
commands:

```toml
[[memory.heavy]]
name = "make-e2e"
match = '^make\s+e2e\b'
cost_gb = 3.0
```

Text inside quotes and heredoc bodies is ignored everywhere in the hook: `git commit -m "fix
jest flake"` is not a jest run, and a PR body that mentions `npm run build` holds nothing.

**Turn it off:** `hold_heavy = false` (also turns off bookings).

## Rule: book the memory a heavy command will use

**The gotcha.** Holding alone doesn't stop the dev-server race above: both sessions check within
the same second, before either server has allocated anything, and both see 7 GB.

**What happens now.** Every heavy command the hook lets through writes a booking of its cost
(`~/.local/state/roommates/memory-bookings/`), and the check and the booking happen under one
file lock. The next session's check subtracts it. In `bench/memory/results.md`, three processes
start the same 3 GB command at one instant with memory for one: with bookings one runs in each
of 20 trials; with bookings turned off all three run, every time.

A booking ends:

- when its Bash tool shell exits. The hook can't see that shell, because Claude Code starts it
  after the hook answers, so the booking remembers the command text and the Claude Code process
  above the hook. Later checks look for a tool shell under that process running that command.
  For the first 5 s (`booking_grace_seconds`) it counts even with no shell, since the shell may
  not exist yet.
- for dev servers, only when their hold time runs out (5 min), because a server started with
  `dev-server run` or `setsid` outlives its shell and is still compiling.
- when its Claude Code process exits, or after `booking_max_seconds` (600) at most.

Bookings also shrink as memory is actually used: their total is reduced by how far RAM available
has dropped since the oldest of them was written. A dev server that has taken its 3 GB is
already counted in RAM available and should not be counted twice.

## mem-watch

**The gotcha.** Swap headroom hides danger. A machine with 0.8 GB of RAM available and 6 GB of
swap free reports 6.8 GB of headroom and looks fine, but every new allocation now pages
something out, and on WSL2 the whole VM can freeze before Linux's OOM killer acts.

**What happens now.** A timer runs `mem-watch` every minute. Each run:

- **warns** when headroom (RAM available + free swap) is under `warn_gb`, or RAM available alone
  is under twice `kill_gb`, with a notification naming the biggest users, at most every
  `notify_every_minutes` (10);
- **stops idle sessions** when headroom is under `reap_gb`: `stop-idle-sessions` in pressure
  mode with a 10-minute idle threshold (`pressure_idle_minutes`), longest idle first, until what
  they free would lift headroom back;
- **stops the biggest agent job** when RAM available alone is under `kill_gb`, whatever swap is
  left: SIGTERM to a Bash tool shell and its descendants (children first), SIGKILL if the same
  job (same pid and start time) is still there at the next run. Jobs under `kill_min_job_gb` (1)
  are left alone;
- **reports OOM kills** logged since the last run (kernel and earlyoom, from `journalctl`, or
  `dmesg` if your user may read it). When a kill happened inside a test-pg container (its memory
  cgroup is a Docker or Podman container with the `roommates.test-pg` label), the log line and
  the notification name the container: its test database outgrew its own memory cap, the machine
  didn't run out. That costs one `docker inspect` per container named, and only when there was a
  kill.

An *agent job* is a Bash tool shell (Claude Code runs each command in `bash -c 'source
.../shell-snapshots/snapshot-*.sh ... eval ...'`) plus everything under it in the same Unix
session. That definition is what keeps the rest safe: a dev server started with `setsid` (as
`dev-server run` does) has its own session and is never part of a job; MCP servers and the
Claude Code process are parents or siblings of tool shells, never members; tmux, screen and MCP
servers are cut out even when started from a tool shell; and the job `mem-watch` itself runs in
is skipped.

```
mem-watch --status        headroom, thresholds, memory by process family, biggest agent jobs
mem-watch --dry-run       one check that only prints what it would do
mem-watch --test-notify   send a test notification
```

Notifications: `notify-send` on Linux, `osascript` on macOS, a Windows toast through
`powershell.exe` on WSL2. `[general] notify` picks one or turns them off.

## stop-idle-sessions

**The gotcha.** A session you finished with this morning still holds its Claude Code process and
its MCP servers, often hundreds of megabytes each, mostly swapped out until memory gets tight.

**What happens now.** `stop-idle-sessions` sends SIGTERM to a session's Claude Code process only
when all of these hold:

- its entry in `~/.claude/sessions/<pid>.json` matches the live process (`procStart` equals the
  process's start time), so a reused pid is never stopped;
- its status is `idle`, and has been for longer than `--idle` minutes (`idle_minutes`, 60);
- its transcript hasn't been written for that long either;
- no Bash tool shell runs under it (a foreground command, a background task, a monitor);
- it isn't the session running the command;
- it isn't a session it stopped before that came back with no new turn (below).

The chat stays in your history: resuming it starts a new process, a few seconds slower than a
live one. One blind spot: a wake-up scheduled inside a session (a loop, a session cron) is
invisible from outside, so an idle session waiting on one gets stopped too. A session in a
terminal is stopped the same way; `claude --resume` brings it back.

```
stop-idle-sessions --dry-run                  what would be stopped, and why the rest are kept
stop-idle-sessions --idle 90
stop-idle-sessions --idle 10 --pressure-gb 4  only while headroom < 4 GB, until it would recover
```

The timer runs it every 30 minutes. Each stop is logged to
`~/.cache/roommates/stop-idle-sessions.log`. `CLAUDE_CONFIG_DIR` is honoured.

**Sessions the app reopens.** The Claude desktop app restarts the process of a chat that is open
in a tab or split, often minutes after it was stopped, with no new message. Stopping it again
frees its memory only until the next restart, so the same chats came back in the log every half
hour. So each stop is remembered (session id and time, for 7 days, in
`~/.local/state/roommates/memory/stopped-sessions.json`), and a session that was stopped before,
now runs in a new process, and has had no turn since is kept:

```
keep 221698 'Fix the checkout totals': reopened with no new turn since it was stopped at 2026-12-04 10:44; close it in the app to free ~380 MB
```

The log gets that line once per reopened process, not every run; `--dry-run` always shows it.
"No turn since" means no transcript record with a `timestamp` newer than the stop. The
transcript's modification time can't tell: Claude Code writes untimestamped bookkeeping records
(title, cost, mode) into it when its process stops and again when it starts. If there is no
transcript to read, the session is stopped as before. Under memory pressure (`--pressure-gb`, and
mem-watch's `reap_gb` path) a reopened session is stopped like any other, since then the memory
matters more than the churn. A chat you write in again is a normal session from then on.

## earlyoom (Linux and WSL2, optional)

`plugins/roommates-memory/system/` has an `/etc/default/earlyoom` template and a systemd drop-in
with the capabilities its `-p` flag needs. Install by hand with sudo; the steps and every flag are
explained in the file. It acts on RAM alone (`-s 100,100`), prefers test runners and type
checkers, and avoids the system, databases, shells and `claude`. mem-watch acts first, on agent
jobs only; earlyoom is the backstop for everything else.

## Kill switches

| What | How |
|---|---|
| The whole hook | `[hooks] heavy-cmd-guard = false`, or `ROOMMATES_DISABLE=heavy-cmd-guard` (or `all`) |
| One rule | `[memory] cap_workers`, `deny_fanout`, `hold_heavy` = `false` |
| mem-watch, stop-idle-sessions | `roommates services` to stop their timers |

The hook fails open: a crash, a bad config file or a timeout lets the command run, and the
error goes to `~/.cache/roommates/hooks.log`.

## Cost

On the bench machine (`bench/memory/results.md`, 300 runs each), the hook's check for a command
that can't be heavy takes about 1 µs, and the heavy path with plenty of memory about 2 ms (most
of it reading the process table). As a process, a common-path hook call takes about 25 ms, nearly
all of it Python starting and importing the shared library.

## What is untested

- **macOS.** Memory comes from `vm_stat` and `sysctl`, processes from `ps`, with the process
  group standing in for the Unix session. None of it has run on a real Mac. The session
  registry's `procStart` was checked only on Linux; if its format differs on macOS,
  `stop-idle-sessions` keeps every session (the pid-reuse guard fails safe).
- **WSL2** is where this was written. The hook script (fed events on stdin), `mem-watch
  --status`, `mem-watch --dry-run` and `stop-idle-sessions --dry-run` ran against the real
  machine; the stop and kill paths ran only against fake process tables in the tests, never for
  real. I checked the booking's two lookups by hand from inside a real Bash tool call: the
  registry walk finds the Claude Code process, and the command text matches that call's tool
  shell (with quotes and doubled spaces in it). The hook has not yet run as an installed plugin
  inside a live session.
- **earlyoom** was written against the Debian/Ubuntu package; other distributions' units and
  versions may differ (older earlyoom has no `--prefer`/`--avoid`).
- **OOM reporting** depends on `journalctl` or a readable `dmesg`; without either it reports
  nothing.
- The default costs are estimates; see the table above.
