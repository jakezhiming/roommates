---
name: to-worktree
description: Move this task's uncommitted changes out of a repo's main checkout into a worktree of their own and keep working there, so the checkout is free for the human, their dev server and other sessions. Nothing is committed. Use on "/to-worktree", "move this to a worktree", "free up the checkout". Reverse of to-checkout.
argument-hint: "[slug] [--type fix|feat|...]"
---

# To worktree

Move this task's uncommitted work from the main checkout into
`<repo>/.claude/worktrees/<slug>` on a new branch `<type>/<slug>`, then carry on there. The
`worktree-move` command does the move: it copies the changes as a git patch plus the untracked
files, checks the copy, and only then reverts those paths in the main checkout. It never uses
the shared `git stash`, and it keeps a backup of what moved.

## 1. Scope

1. `git -C <main> status --short`. The task's paths are the files this session edited or created.
   If this session didn't make the changes, show the list and ask which paths to move. Other
   people's dirty files stay where they are.
2. Local commits: if the main checkout's branch has commits for this task that aren't pushed,
   stop and ask. This moves uncommitted work only (the new worktree starts from the main
   checkout's HEAD, so those commits come along, but the main checkout keeps them too).
3. Slug: the argument, else a short kebab-case name for the task. Type: `fix`, `feat`, `docs`,
   `chore`, ... as fits.

## 2. Dry run, then move

```bash
worktree-move -C <main> out <slug> [<task paths>...] --type <type> --dry-run
worktree-move -C <main> out <slug> [<task paths>...] --type <type>
```

Leave out the paths when every change in the checkout is this task's. Check the dry run's list
before the real run.

To start from the latest base instead of the checkout's HEAD: `git -C <main> fetch origin <base>`
and add `--base origin/<base>`. The changes then go through a 3-way merge; on a conflict the
move is refused and nothing changes.

**If it refuses**, it says why and nothing was changed (slug or branch taken, no changes, a
merge conflict in progress, a patch that doesn't apply). Fix the cause or ask.

## 3. Make the worktree runnable (only if you'll run things there)

- Node: `ln -s <main>/node_modules <wt>/node_modules` (shows as untracked; never stage it), or
  install with the project's package manager.
- Python: `uv run ...` or the project's tool builds the worktree's own environment.
- Servers started from the main checkout don't serve these changes. Start your own from the
  worktree, on a free port.

## 4. Carry on in the worktree

Every read, edit and command for this task now uses the worktree path. Tell the user if they
were about to test in the main checkout.

## 5. Report

The worktree path and branch, the base commit, the files moved, any dirty files left in the main
checkout, and the backup path it printed.
