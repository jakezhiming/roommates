---
name: handoff
description: Hand this session's task or open question to a fresh session. Writes a short, self-contained prompt from what this session already knows, saves it to a file, prints it and copies it to the clipboard. Use on "/handoff", "write a handoff", "continue this in a fresh session", or when the context is long and the next message starts a new phase. Two modes: do (task defined) and discuss (still open).
argument-hint: "[task or topic for the new session] [--do | --discuss]"
---

# Handoff

The argument is the task or topic for the new session. With no argument, infer it from the
conversation and say your assumption in one line.

The next session is capable: it can read code and run commands. Give it a running start, not a
full briefing. Pass on only what it can't cheaply rediscover. A short prompt is the point.

## Rules

- **Fast, no research.** Don't run commands, read files or search to improve the handoff. If a
  fact is missing, say it's unknown in one clause.
- **Handoff first.** If the user's message asks for other work too, write the handoff before any
  other tool call, from the state as it is now.
- If this session will keep working on overlapping files, branch or worktree, say so in one
  line in the prompt, so the two sessions don't collide.
- No secrets, tokens or passwords in the prompt: it is saved to a file and the clipboard.

## 1. Mode

`--do` or `--discuss` settles it. Otherwise lean to **discuss**: a session that talks when you
wanted action costs one reply; one that acts when you wanted to talk wastes its whole run.
Pick **do** only when the task has a clear "done", the deliverable is named, and the design
questions are settled.

## 2. Write the prompt

**Discuss (5 to 12 lines):** the topic and where the conversation stands; what's decided (one
line each); the open questions; the facts it can't rediscover (exact ids, error strings, PR
links, key paths), with guesses labelled unverified. End with: "This is a discussion, not a go.
Get oriented (read-only), then give a short summary of the problem with one real example, the
open questions and your recommendation on each. Don't edit files, commit or open PRs until the
user says so."

**Do (10 to 20 lines, 20 is a hard cap):** the task and what "done" looks like; the facts it
can't rediscover; dead ends already ruled out; unverified hypotheses, labelled; the branch or
worktree to work in; what to deliver and when to stop and report. End with: "The user hasn't
read this prompt. Start your first report with the problem in one plain sentence and a real
example. Don't commit, push or open a PR until the user has checked the work."

Leave out: rules the next session loads anyway (CLAUDE.md), the story of how you got here, and
code pointers one search would find. Over the cap, cut suggested approaches first.

## 3. Save and deliver

Save, print and copy it in one step:

```bash
handoff-save --title "<imperative title, under 60 chars>" <<'EOF'
<the prompt>
EOF
```

It prints the prompt, the file path (under `~/.local/state/roommates/handoffs/`) and whether the
clipboard got it. If the session has a task-chip tool (the desktop app's `spawn_task`), you may
also create a chip with the same title and prompt; nothing depends on it.

Reply in two or three lines: the mode and why, the file path, and how to start it:
`claude "$(cat <path>)"` in a new terminal (or paste from the clipboard). Don't repeat the prompt.
