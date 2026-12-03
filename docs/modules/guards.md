# Guards (`roommates-guards`)

Four hooks that catch mistakes I kept seeing once several Claude Code sessions ran side by side:

| Hook | Runs on | What it does | Default |
|---|---|---|---|
| `self-match-guard` | every Bash and Monitor call | denies a `pgrep -f` / `pkill -f` whose pattern matches its own shell | on |
| `agent-model-nudge` | every Agent call | asks a read-only helper to run on the cheaper model, once | on |
| `write-guard` | every Bash and Monitor call | asks or denies on commands that match your own rules | **off** |
| `context-nudge` | every prompt you send | past a context size, reminds the agent to offer a handoff | on |

Three of them fail open: if one crashes or the config file is broken, it prints nothing and the
session carries on as if it weren't installed. The write guard is the exception: once you turn
it on, it fails closed (see below).

## Install and configure

```
/plugin marketplace add jakezhiming/roommates
/plugin install roommates-guards@roommates
```

Every setting lives in `~/.config/roommates/config.toml` (or `$ROOMMATES_CONFIG`) and is
optional. [`config.example.toml`](../../plugins/roommates-guards/config.example.toml) lists every
key this plugin reads, with its default, and a commented set of example write rules.

Turning a hook off, two ways:

```toml
[hooks]
agent-model-nudge = false
```

or for one session or one shell, `ROOMMATES_DISABLE=agent-model-nudge` (comma-separated names,
or `all`) in the environment Claude Code starts from.

`python3 plugins/roommates-guards/doctor.py` prints each hook's on/off state and why, checks
the settings, and compiles every write rule:

```
ok python: 3.12.3
ok python3: /usr/bin/python3
ok config: ~/.config/roommates/config.toml
ok hook self-match-guard: on (default)
ok hook agent-model-nudge: on (default)
ok hook context-nudge: off (config)
ok hook write-guard: on (config)
ok guards.agent_model: valid
ok guards.context: valid
fail write rules: rule 2: bad `match` regex '(oops': missing ), unterminated subpattern at position 0 (the write guard asks on every command until this is fixed)
```

What each hook costs per call, measured with
[`bench/guards/hook_latency.py`](../../bench/guards/hook_latency.py) (each hook run as Claude Code
runs it: a fresh `python3`, or `sh` for the write guard's entry script, with the event on stdin;
median of 20 runs; Linux x86_64 under WSL2, Python 3.12):

| Case | Median |
|---|---|
| self-match-guard, `ls -la` | 29.7 ms |
| self-match-guard, `pgrep -f` wait loop (denied) | 30.5 ms |
| write-guard, off (the default) | 2.3 ms |
| write-guard, on with 10 rules | 57.5 ms |
| agent-model-nudge, a writing helper | 30.2 ms |
| context-nudge, 2000-record transcript | 26.0 ms |

Almost all of that is Python starting up; with the write guard off, Python never starts. Run the
script on your own machine for your numbers.

## self-match-guard

**The gotcha (Linux and WSL).** Claude Code runs every Bash command as
`bash -c '<the whole command>'`. That shell's own command line contains everything you typed,
including the pattern you hand to `pgrep -f`. With the procps `pgrep` that Linux and WSL ship,
this wait loop never ends, because `pgrep` always finds one match, the shell running the loop:

```
until ! pgrep -f job.py; do sleep 3; done; tail -5 job.log
```

An "is it still running?" check always says yes, and `pkill -f job.py` kills the calling shell:
in `pkill -f job.py; echo done`, the shell gets SIGTERM and `done` never prints. The usual fix
is to bracket one letter, `pgrep -f '[j]ob.py'`: the regex still matches `job.py` in the real
process, but the shell's command line now holds `[j]ob.py`, which the regex doesn't match.

You can see it on any Linux box (`$RANDOM` keeps the name unique):

```
$ n=probe-$RANDOM; bash -c "pgrep -f $n; echo exit \$?"
48213
exit 0
$ bash -c "pgrep -f '[p]robe-1234'; echo exit \$?"
exit 1
```

macOS doesn't have this problem by default. Its BSD `pgrep` and `pkill` leave out their own
ancestors, the calling shell included, unless you pass `-a` ("include process ancestors in the
match list"). So on a Mac, `pgrep -f job.py` in a wait loop works, and `pgrep -af job.py` falls
into the same trap. Careful: `-a` means something else on Linux (`--list-full`, print the whole
command line), so `pgrep -af` is a common habit carried over from Linux.

**What the hook does.** For each `pgrep` or `pkill` call that has `-f` (or `--full`, or any flag
bundle with `f` in it, like `-af`), it reads the pattern as an extended regex and checks it
against the command's own text. If it matches, the call is denied, and the reason gives the
fixed command with the first letter bracketed. On macOS it only checks calls that also have
`-a`, since without it the shell can't match, and the reason adds that dropping `-a` works too.
On Linux and WSL it checks every `-f` call:

```
roommates self-match guard: `pgrep -f job.py` matches this command's own text. ...
Bracket one letter so the pattern no longer matches itself:
until ! pgrep -f '[j]ob.py'; do sleep 3; done; tail -5 job.log
```

Details:

- It tokenises the command like a shell would (quotes, `;`, `&&`, `||`, pipes, subshells,
  `$(...)`, backticks, comments, heredocs) and follows `bash -c '...'`, `sh -lc`, `watch`,
  `eval`, `timeout`, `sudo`, `env`, `nice` and a script fed to `bash <<EOF`. A `pgrep -f` inside
  a commit message heredoc or a `grep 'pgrep -f'` is data, not a call, and passes.
- A bracketed pattern passes unless the bare name also appears elsewhere in the command
  (`python3 job.py & until ! pgrep -f '[j]ob.py' ...` still matches, through `job.py`), and then
  the reason says to start the job in a separate call.
- Patterns built from `$var` or `$(...)` are skipped: their value isn't known until the shell
  runs. So are `-x` (the pattern must match the whole command line) and `-v` (inverted).
- An alternation gets every branch bracketed: `'a.py|b.py'` becomes `'[a].py|[b].py'`.
- Without `-f`, `pgrep` and `pkill` match process names only, so they pass. `killall` matches
  process names too and isn't checked.

It doesn't know about aliases or shell functions that wrap `pgrep`, and it doesn't try to tell
whether the shell's text would match in a different encoding (a pattern holding a `'` can
behave differently once Claude Code escapes the quotes).

**Turn off:** `[hooks] self-match-guard = false` or `ROOMMATES_DISABLE=self-match-guard`.

## agent-model-nudge

**The gotcha.** A helper agent started with no `model` runs on the session's model. When that is
the expensive one, a read-only sweep ("Check every page for broken links", "Audit the login
flow", "Summarise yesterday's logs") burns the expensive model on work the cheaper model does
just as well. Nobody notices, because nothing fails.

**What the hook does.** When a helper:

- is a type that inherits the session's model (`general-purpose`, or no `subagent_type`; forks
  always pass),
- would run on an expensive model (`model` unset, `inherit`, or one of `expensive_models`; when
  `model` is unset, the hook reads the session's model from the transcript, and a session that is
  already on a cheap model passes), and
- has a description that reads as read-only work,

it is denied once:

```
roommates agent-model nudge: this helper looks read-only ('Audit the login flow') and would run
on the session's model (claude-opus-...). Read-only work (checks, reads, audits, sweeps,
research, labelling) is usually fine on a cheaper model: resend with `model: "sonnet"`. If it
really needs that model (it writes code, or it is a hard judgment call), resend this
exact call unchanged within 30 minutes and it goes through.
```

The resend rule is what keeps the expensive model available: the hook stores a hash of the call
under `~/.local/state/roommates/agent-model-nudge/`, and the same call sent again inside the
window passes. Old entries are pruned on each write.

"Reads as read-only" is a word list, on purpose (cheap, predictable, easy to tune). A
description needs a read word (`check`, `audit`, `sweep`, `research`, `verify`, `find`,
`summarise` ...). A write word as the first word rules it out ("Fix failing check"). A read word
as the first or last word rules it in ("Login fix check"). Otherwise any write word (`fix`,
`implement`, `add`, `refactor`, `write` ...) rules it out. The description is used, or the
prompt's first line when the description is empty. Both lists, the model names, the cheap
model, the gated types and the window are in `[guards.agent_model]`.

A wrong guess costs one round trip: the agent resends and carries on.

**Turn off:** `[hooks] agent-model-nudge = false` or `ROOMMATES_DISABLE=agent-model-nudge`.

## write-guard

**The gotcha.** A session in bypass-permissions mode runs everything without asking. That's what
makes it useful, and it's also how an agent "tidies up" with `git push origin main`, runs
`terraform apply` while checking a plan, or pipes a cleanup script into the production database.

**What the hook does.** It's off until you turn it on, and it has no rules until you write them:

```toml
[hooks]
write-guard = true

[[guards.write.rules]]
match = '\bgit\s+push\b[^;&|\n]*\b(main|master)\b'
decision = "ask"
reason = "pushes to the default branch"

[[guards.write.rules]]
match = '(?is)^(?=.*\bpsql\b)(?=.*prod-db\.example\.com)(?=.*\b(drop\s+(table|database|schema)|truncate)\b)'
decision = "deny"
reason = "drops or truncates tables on the production database; run it yourself if you mean it"
```

- `match` is a Python regex searched in the command text. The text is the command as written
  (heredoc bodies included) plus the contents of files fed to its stdin: `psql < cleanup.sql`
  and `cat cleanup.sql | psql` are both checked against what's inside `cleanup.sql`.
- `unless` (optional) exempts a command that also matches it, for example `--dry-run`.
- `decision = "ask"` puts the command in front of you, in every permission mode. `"deny"`
  blocks it and shows `reason` to the agent. Deny beats ask when several rules match.
- A command no rule matches runs with no prompt. Reads stay unprompted.

The example config has a commented set to start from: pushes to the default branch,
force-pushes, `kubectl` writes without an explicit `--context`, `kubectl` writes to a named
production context, `terraform apply`/`destroy`, `DROP TABLE`/`TRUNCATE` through `psql` against
a placeholder host, `npm publish`, and `gh pr merge`. Replace the placeholder names with yours.

To try a command against your rules without running it (with the guard turned on; no output
means no rule matched):

```
echo '{"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}' \
  | python3 plugins/roommates-guards/hooks/write_rules.py
```

**Why it fails closed, and how.** A guard that silently stops guarding is worse than none,
because you stop watching. Claude Code treats a hook that crashes or times out as a
non-blocking error and runs the command anyway. So:

1. `hooks.json` runs `sh .../write_guard.sh || exit 2`. That POSIX sh script decides "is the
   guard on?" before any Python runs: it exits 0 when `ROOMMATES_DISABLE` lists `write-guard` or
   `all`, or when no line in the config file could turn it on (the default). The text check is
   loose on purpose, so every TOML spelling counts, `hooks = { write-guard = true }` included: any
   non-comment line with `write` and later `true` starts Python, which decides from the parsed
   config. Otherwise it starts no Python.
2. `hooks/write_guard.py` is a small stdlib-only wrapper. It runs the rules engine
   (`hooks/write_rules.py`) in a child process with an 8-second budget, under the 10-second hook
   timeout. A crash, a syntax error, a bad rule, a broken config file that turns the guard on,
   or a run past the budget answers `ask`, with the error in the reason.
3. If the wrapper itself can't run (no `python3`, a `python3` stub that fails, a broken file),
   the sh script prints why and exits 2, which blocks the command and tells the agent why.

So failing closed only applies once you've turned the guard on. With it off, nothing here ever
needs Python, and a machine without a working `python3` runs commands as usual.

**What it can't see.** It's a seatbelt, not a sandbox:

- a script file that runs the dangerous part (`./deploy.sh`, `python3 migrate.py`): only the
  command line and stdin feeds are read, not scripts it executes;
- aliases, shell functions, and anything assembled at run time (`$CMD`, `eval "$(...)"`,
  base64-decoded commands);
- tools that don't go through Bash or Monitor (an MCP server with write access, a file edit
  that a later command picks up);
- anything your regexes don't describe.

**The cost of failing closed.** With the guard on, every Bash command needs a working `python3`:
without one, the guard can't check anything, so it blocks. On a Mac without the command line
tools installed, `python3` is a stub that fails, so install them before turning the guard on.
`doctor.py` reports a missing `python3` as a failure when the guard is on and a warning when
it's off (the other three hooks fail open and are simply skipped).

**Turn off:** `[hooks] write-guard = false` (the default) or `ROOMMATES_DISABLE=write-guard`.
The kill switch is clean: exit 0, no output, no prompt.

## context-nudge

**The gotcha.** Every model step re-reads the whole context. A session that has grown to 400k
tokens makes every later turn slower and dearer than the same turn in a fresh session, and the
start of a new piece of work ("now build it", "next, the follow-ups") is the cheapest moment to
move on. In the middle of a session, nobody thinks to.

**What the hook does.** On each prompt you send, it reads the tail of the session's transcript
(up to 2 MB, never the whole file), takes the last main-thread usage record (input plus cache
read plus cache creation tokens; helper-agent records and zero-usage records are skipped), and,
when the context has reached `first_tokens` (default 250000) and then each further
`step_tokens` (default 100000), adds a note to the agent's context:

```
Context is now about 262k tokens, and every step re-reads all of it. If this message starts a
new phase or a separate piece of work (building once a decision is settled, follow-ups after a
PR is open, a new topic), offer to hand it off to a fresh session first ...
```

It's silent the rest of the time, and silent again until the next step. When the context
shrinks (after a compaction) it starts counting again. State is one small file per session in
`~/.local/state/roommates/context-nudge/`, pruned after 14 days.

**Why 250000.** The cost of a step grows with the context, not with the share of the window it
fills, so the threshold is an absolute number. 250000 is past the 200k window most models
default to, so on those sessions the nudge stays quiet and auto-compaction is what keeps the
context in check; it fires on long-context sessions, where nothing else stops growth. If you
want a nudge on a 200k window before compaction, set `first_tokens = 120000`. I didn't scale it
by window size because the hook can't see the window: the hook input doesn't carry it, and the
model name in the transcript doesn't say whether the long-context option is on.

**Turn off:** `[hooks] context-nudge = false` or `ROOMMATES_DISABLE=context-nudge`.

## Tested where

The tests (`tests/guards/`) run on Linux with Python 3.9 and a current Python. They cover each
hook decision with table-driven cases, fail-open behaviour on garbage input and broken config,
the kill switches, and for the write guard a crashing, hanging, mis-answering and unparseable
rules engine, plus the `hooks.json` command line run through `sh`.

The self-match tests run every table case under both platform rules (Linux and macOS), and
one test runs the real `pgrep` on the machine it's on and checks that the guard's verdict
agrees: on Linux the plain pattern finds its own shell, on macOS only `-a` does. CI runs that on
a macOS runner.

Each hook has also fired in a live Claude Code session with the plugin loaded: a denied
self-matching `pgrep -f`, a write-guard rule, the helper-model nudge and the context nudge. The
`Task` tool name is matched for older Claude
Code releases but I haven't run one.
