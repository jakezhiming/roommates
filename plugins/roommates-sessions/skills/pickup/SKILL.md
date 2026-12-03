---
name: pickup
description: Pick up another Claude Code session's work in this one, usually one whose prompt cache went cold. Finds it by title words or id, reads a short digest instead of the raw transcript, checks that its worktrees and PRs are still there, then carries on without redoing finished work. Use on "/pickup <title or id>", "continue from session X", "pick up where <session> left off".
argument-hint: "<title words or session id> [what to do next]   (no argument: list recent sessions)"
---

# Pickup

The argument names the old session (title words or an id prefix). Words after it that read as
an instruction ("... and fix the failing test") are what to do once you're oriented.

## 1. Find the session

Run, in one command:

```bash
out=$(mktemp "${TMPDIR:-/tmp}/pickup-XXXXXX") && session-digest <session words> --out "$out"
```

- **No argument:** run `session-digest --limit 10` and ask which one, naming each by title and
  last reply time.
- **Exit 2 (several match):** ask which, then rerun with its id.
- **Exit 1 (no match):** show the recent list it printed and ask.

## 2. Check that continuing here is right

Read the header it printed before the body.

- **Process: running** (busy), or **may still be running**: the old session may still be
  working. Say so, don't touch its worktrees, and ask whether to go on anyway. A session that is
  running but idle is only kept open; carry on, but don't stop its servers or jobs without
  asking. Before you stop or restart anything it started, end its process first (the pid is in
  the header): `kill <pid>`, then check it exited. While it lives, each of its background jobs
  that finishes wakes it for a full-price turn on a cold cache.
- **Prompt cache: warm**: its next turn is cheap. Say "still warm for about N min; going back
  there is cheaper unless you want a fresh context" and ask whether to continue here.
- Otherwise carry on.

## 3. Read the digest

Read the digest file in full. It has the old session's last compaction summary, the user's
messages and the replies since then (long ones trimmed), commands run, files edited, PRs and the
live state of its checkouts. Tool output is not in it.

- Claims in it were true when written. Only the "state now" lines are live.
- Never read the transcript file whole: it can run to millions of tokens. For one missing detail
  (an exact command or error string), grep it:
  `grep -a -m3 -o '.\{0,300\}<term>.\{0,300\}' <transcript path>`.

## 4. Check the live state (read-only)

Only what the digest names; don't rerun the old session's research or tests.

- Each worktree or checkout: `git -C <dir> status --short` and `git -C <dir> log --oneline -5`.
- Each PR, when `gh` is installed:
  `gh pr view <url> --json state,isDraft,mergedAt,headRefName`.

## 5. Take over

- A worktree from the old session that still exists is this task's worktree now: work in it,
  don't create another. If it's gone but its branch has unmerged work, make a new worktree from
  that branch.
- Don't redo finished work. Don't message the old session.
- If you can rename sessions (the desktop app's session tools), name this one
  "<old title> (cont.)".

## 6. Report, then go on

- One line: which session (title, how long since its last reply).
- Three to six bullets: the task; what's done (with PR links); what's open (the old session's
  "not done" notes and the user's last unanswered ask); where the work lives (worktree, branch,
  uncommitted and unpushed counts, PR state).
- What you verified just now and what you took from the digest without checking.
- The next step.

If the argument included an instruction, carry it out now. Otherwise ask before going ahead.
