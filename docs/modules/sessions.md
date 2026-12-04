# Sessions (`roommates-sessions`)

Continuity between sessions, and tidying up after them. When I run many sessions, work moves
between them all the time: one runs long and I want a fresh context, one crashes, one goes cold
overnight, one started in the main checkout when it should have had a worktree. This plugin
makes those moves cheap and safe.

| Tool | Kind | What it's for |
|---|---|---|
| `session-digest` | CLI | a short digest of another session, instead of its raw transcript |
| `pickup` | skill | continue another session's work from its digest |
| `handoff` | skill + `handoff-save` CLI | write a prompt for a fresh session, save it, copy it |
| `worktree-sweep` | CLI + optional timer | remove worktrees that sessions left behind, once nothing can be lost |
| `to-worktree`, `to-checkout` | skills + `worktree-move` CLI | move uncommitted work between the main checkout and a worktree |

There are no hooks in this plugin. Nothing runs unless a skill, you, or the optional timer runs it.

## Install and config

```
/plugin install roommates-sessions@roommates
```

The CLIs are on the Bash tool's PATH while the plugin is enabled. For your own terminal or the
timer, run `roommates link` (core plugin) to put shims in `~/.local/bin`.

Every key is optional. The defaults:

```toml
[sessions]
worktree_roots = []                       # where your repos live; the sweep does nothing until set
worktree_dir = ".claude/worktrees"        # where worktree-move creates worktrees, per repo
worktree_globs = [".claude/worktrees/*"]  # which worktrees the sweep may remove
sweep_min_age_minutes = 60
stale_dirty_days = 3                      # uncommitted work untouched this long is called stale; 0: off
digest_max_chars = 24000                  # about 6k tokens
```

`python3 doctor.py` in the plugin folder (or `roommates doctor`) checks Python, git, the config,
stale worktrees (below), a clipboard tool, that transcripts are where it expects, and the sweep
timer.

## session-digest

**The gotcha.** A session's prompt cache expires a while after its last turn (5 minutes or an
hour, depending on how it was written). After that, resuming it means paying to read its whole
context again, which for a long session is most of a context window, and you inherit all the
stale turns with it. Starting fresh is cheaper, but then the new session knows nothing: you end
up pasting bits of the old conversation, or the new session re-does research the old one
already finished.

`session-digest` reads the old transcript and writes the part a new session can't cheaply
rediscover (paths in these examples are shortened with `~`; the tools print them in full):

```
$ session-digest
2026-12-02 14:05 GMT+1  3f2a9c1e  demo: checkout flow  [~/code/demo-app]  cache cold since 2026-12-02 15:05 GMT+1, 182k context
2026-12-02 11:40 GMT+1  b71c0d22  demo: search page  [~/code/demo-app]  cache warm, ~12 min left, 64k context, running

$ session-digest checkout flow --out /tmp/digest.md
# Session digest: demo: checkout flow
- Session id: 3f2a9c1e-...
- Process: not running (transcript last written 50 min ago)
- Prompt cache: cold since 2026-12-02 15:05 GMT+1 (1h cache, estimate); last context 182k tokens
- Last directory: ~/code/demo-app/.claude/worktrees/checkout-fix (branch fix/checkout-fix)
- PRs: https://github.com/example/demo-app/pull/42
- Files edited: .../src/cart.py (4), .../tests/test_cart.py (2)
- Checkouts it worked in, state now:
- ~/code/demo-app/.claude/worktrees/checkout-fix on fix/checkout-fix: 1 ahead, 0 behind upstream, 1 uncommitted
     M src/cart.py
- Digest: /tmp/digest.md (14210 chars, about 4k tokens)
```

The body has the latest compaction summary (it stands in for everything before), then each user
message since then with the commands run and the assistant's replies. Tool output, thinking,
sidechains (subagents), system reminders and slash-command noise are left out. Long text keeps
its start and its end, because a reply's "not done yet" notes are usually at the end. When the
body is over `digest_max_chars`, the oldest turns after the summary go first; the header, the
summary and the newest turns stay.

How it works: transcripts are JSONL under `$CLAUDE_CONFIG_DIR/projects/` (default `~/.claude`).
It streams the file line by line, so a transcript of hundreds of MB doesn't get loaded whole, and
skips records it doesn't know. "Running" comes from Claude Code's session registry
(`~/.claude/sessions/*.json`), checked against the live process (and on Linux its start time, so
a reused pid doesn't count). "Warm" is an estimate: the time since the last reply against the
cache TTL that reply recorded (5 minutes assumed when the transcript doesn't say). Times are in
your local timezone, labelled. A query is an id prefix, title words, or a pasted
`<title> (<full id>)`; several matches are listed and it exits 2.

It only reads. There's nothing to turn off.

## pickup and handoff

**The gotcha for pickup.** "Continue from yesterday's session" by reading its transcript costs
as much context as the session itself, and the new session tends to redo work it doesn't know
was finished. `pickup <title or id>` runs `session-digest --out`, reads the digest, checks the
worktrees and PRs it names are still there (`git status`, `gh pr view` when `gh` is installed),
then carries on. If the old session is still running or its cache is still warm, it says so and
asks first, because going back there is cheaper.

**The gotcha for handoff.** A long session drifts: its context fills with things that no longer
matter, and the next task inherits them. `handoff` writes a short prompt for a fresh session from
what this one already knows (no new research), in one of two modes: **do** (the task is defined,
here's what done looks like) or **discuss** (the scope is still open; the new session reads and
asks before it builds). It leans to discuss.

It saves the prompt with `handoff-save`, which writes
`~/.local/state/roommates/handoffs/<date>-<slug>.md`, prints it, and copies it with the first
clipboard tool that works: `pbcopy` (macOS), `clip.exe` (WSL), `wl-copy` (Wayland), `xclip` or
`xsel` (X11). Then `claude "$(cat <path>)"` in a new terminal starts the next session.

```
$ handoff-save --title "Fix checkout rounding" prompt.md
...the prompt...
---
saved: ~/.local/state/roommates/handoffs/2026-12-02-fix-checkout-rounding.md
clipboard: copied with wl-copy
```

`--no-clipboard` skips the copy; `--dry-run` writes and copies nothing.

### Plain CLI and the desktop app

Both skills are written for the plain `claude` CLI. In the desktop app, `handoff` may also put
the prompt in a task chip if the app's `spawn_task` tool is there, but nothing depends on it.
`session-digest` reads the same transcripts in both. Two differences I know of: the desktop app
records PR links in the transcript (`pr-link` records), which the digest uses, while in the CLI
it finds PR URLs in the messages and in `gh` commands; and custom session titles come from
`/rename` or the app, else the digest falls back to the first thing you typed.

## worktree-sweep

**The gotcha.** Sessions are told to remove their worktree when done, but a session that
crashes, is stopped to free memory, or just wanders off never gets to that step. Its worktree,
often with a `node_modules` symlink and build output, sits there for weeks, and after a month
nobody knows which of the twenty under `.claude/worktrees/` are safe to delete.

`worktree-sweep` removes one only when it can no longer lose anything:

- it isn't locked (`git worktree lock`);
- `git status --porcelain` is empty, apart from untracked `node_modules` symlinks;
- HEAD is in a remote-tracking branch, so every commit is on a remote;
- no process has its working directory in it or its path on its command line (a dev server, a
  shell, an editor);
- no live Claude Code session's transcript mentions it (by absolute path, or as
  `worktrees/<slug>`; the last 16 MB of each live transcript are searched);
- nothing in it or its git admin dir changed for `sweep_min_age_minutes`.

Then it unlinks the `node_modules` symlinks, runs `git worktree remove` (never `--force`) and
`git worktree prune`. The branch is kept. If git refuses, the symlinks are put back.

```
$ worktree-sweep --dry-run
would remove demo-app/.claude/worktrees/search-page (and unlink 1 node_modules symlink(s))
keep demo-app/.claude/worktrees/checkout-fix: HEAD is not on any remote branch (unpushed commits)
keep demo-app/.claude/worktrees/cart-refactor: uncommitted changes (3 paths, last touched 5 h ago)
keep demo-app/.claude/worktrees/price-alerts: uncommitted changes (8 paths, last touched 4 days ago); stale (over 3 days): look at it, then commit it or remove it yourself
keep demo-app/.claude/worktrees/api-retry: live session 'demo: api retries' mentions it
keep demo-app/.claude/worktrees/onboarding: changed 12 min ago (quiet period 60 min)
```

Scope is narrow on purpose: only repos at or directly under `worktree_roots` (or `--root DIR`),
and only their worktrees matching `worktree_globs`. The main checkout and anything else is never
looked at. With `worktree_roots` empty, it does nothing. A worktree whose directory is already
gone is pruned from git's list.

Ignored files (build output, a copied `.env`) go with the worktree, exactly as with a plain
`git worktree remove`. If a worktree holds an ignored file you can't recreate, lock it.

### Stale uncommitted work

**The gotcha.** A session that crashes or is closed halfway leaves uncommitted changes in its
worktree. The sweep rightly keeps it, every run, and nobody is told: the work sits there until
someone happens to look under `.claude/worktrees/`.

So a kept worktree's line says when its uncommitted changes were last touched: the newest
modification time among the paths `git status` lists, the files inside an untracked folder
included (at most 2000 looked at). A deleted file counts its folder, whose time the deletion set.
The git index and ignored files don't count: `git status` or an editor refreshes the index, and
a dev server writes build output, without anyone touching the work. Past `stale_dirty_days`
(default 3, so a weekend away doesn't trip it) the line says "stale", and `roommates doctor`
warns:

```
warn stale-worktrees: uncommitted changes untouched for 3+ days in ~/code/demo-app/.claude/worktrees/price-alerts (8 paths, 4 days). The sweep never removes uncommitted work: look at each, then commit it or remove the worktree yourself
```

Locked worktrees are left out of the warning, since someone chose to keep them. The doctor's
check stops after 4 seconds and says how many worktrees it got through; `worktree-sweep
--dry-run` checks them all. Set `stale_dirty_days = 0` to turn the warning off.

### The timer and its log

The timer runs it every 30 minutes once you install it (`roommates services install worktree-sweep`);
the log is `~/.cache/roommates/worktree-sweep.log`. Removals and errors are logged every time. A
worktree kept for a reason that lasts until someone acts (uncommitted changes, unpushed commits,
locked) is logged once, then again only when the reason changes: another dirty path count, or
crossing into stale. The last run's reasons are in
`~/.local/state/roommates/sessions/worktree-sweep-kept.json`. To turn the timer off, uninstall
the service or empty `worktree_roots`.

## worktree-move, to-worktree and to-checkout

**The gotcha.** A session starts editing in the main checkout: you asked a quick question, it
became a task. Now your dev server, which runs from the main checkout, serves half-finished
changes, and a second session can't start there without mixing its work in. The fix by hand is a
`git stash`, a `git worktree add`, a `git stash pop`. But the stash is shared by every session on
the repo, so with several sessions running, `stash pop` can pop someone else's entry, and a
conflict halfway leaves work in three places.

`to-worktree` moves the task's changes into `.claude/worktrees/<slug>` on a new branch
`<type>/<slug>`, and `to-checkout` brings them back (to look at the diff in your editor, say).
Both use `worktree-move`, which never touches the stash:

```
$ worktree-move out checkout-fix src/cart.py src/cart/ --type fix
moved 2 changed and 1 untracked path(s)
  from ~/code/demo-app
  to   ~/code/demo-app/.claude/worktrees/checkout-fix (new branch fix/checkout-fix from HEAD 9c1d2e3f4a)
    src/cart.py
    src/cart/rounding.py
    src/cart/fixtures.bin
continue in ~/code/demo-app/.claude/worktrees/checkout-fix
backup: ~/.local/state/roommates/worktree-move/20261202-140512-out-checkout-fix-a1b2c3
```

How it stays safe:

- Tracked changes travel as a binary git patch (`git diff --binary`), untracked files are copied
  byte for byte, symlinks as symlinks. Binary files and staged renames work.
- `out` builds the worktree, applies and checks the copy (byte for byte when it starts from the
  same commit), and only then reverts those paths in the main checkout. If the patch doesn't
  apply, the new worktree and branch are removed and the main checkout was never touched.
- `back` refuses before changing anything when the main checkout has its own uncommitted changes
  in a path the task touches, when an untracked file would be overwritten, or when the patch
  doesn't apply cleanly. Commits made in the worktree come back as uncommitted changes; the
  branch keeps them.
- `back` brings the worktree's ignored files too (a `.env.local`, local certificates), except
  directories you rebuild (`node_modules`, `.venv`, `dist`, `build` and the like, set by
  `[sessions] move_skip_ignored`), which go with the worktree. If an ignored file differs from
  the main checkout's copy, it refuses; `--drop-ignored` keeps the main checkout's and puts the
  worktree's in the backup.
- Every move keeps a backup (the patch plus the untracked and ignored files) under
  `~/.local/state/roommates/worktree-move/` for 14 days.
- Changes always arrive unstaged. Untracked `node_modules` symlinks stay behind.

`--base origin/main` starts the worktree from another commit instead of the checkout's HEAD; the
changes then go through a 3-way merge, and a conflict is refused. `--dry-run` shows what would
move. `back` removes the worktree with `git worktree remove --force`, because its uncommitted
changes and ignored files are still in it at that point, already copied and backed up (apart
from the rebuildable directories it lists as left behind); `--keep-worktree` skips that.

## What is untested

- Linux (WSL2) is where I ran everything. macOS isn't tested: the sweep's process check there
  uses `ps` and `lsof` and keeps every worktree if those fail; `pbcopy` is untested; the timer's
  launchd label (`dev.roommates.worktree-sweep`, which `doctor` looks for) has never been loaded
  on a real Mac.
- The age of uncommitted work comes from file modification times. A tool that keeps old times
  when it writes (`cp -p`, `rsync -t`, unpacking an archive) makes work look older than it is, so
  a fresh copy like that can be called stale. Only checked on Linux (WSL2) filesystems.
- `clip.exe` is given UTF-16 with a byte order mark so non-ASCII text survives; the tests check
  what is sent to a fake `clip.exe`, not what lands on a real Windows clipboard.
- The transcript format is Claude Code's internal format, not a documented API. The digest
  skips records it doesn't know, but a future version could rename fields it relies on
  (`isCompactSummary`, `isSidechain`, `customTitle`, `usage.cache_creation`).
- The cache estimate uses the TTL the last cache write recorded; Claude Code doesn't record when
  the server actually evicts an entry, so "warm" is a best guess.
