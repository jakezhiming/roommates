---
name: to-checkout
description: Bring this task's work from its worktree back into the repo's main checkout as uncommitted changes (so the human can see the diff there), then remove the worktree and keep working in the checkout. Nothing is committed and the branch is kept. Use on "/to-checkout", "move it back to the main checkout", "I want to see the diff". Reverse of to-worktree.
argument-hint: "[slug]"
---

# To checkout

Move this task's work from its worktree into the main checkout as plain uncommitted changes,
carry on there, and remove the worktree. `worktree-move back` does it: it takes the worktree's
commits since it split from the checkout's HEAD plus its uncommitted and untracked files,
applies them to the checkout, checks them, and only then removes the worktree. The branch is
kept, and a backup of what moved is kept for 14 days.

## 1. Find the worktree

The one this session works in, else match the slug against `git -C <main> worktree list`. If
that's ambiguous, ask.

## 2. Preflight

1. `git -C <main> branch --show-current`: expect the branch the worktree was made from. If the
   checkout is on something else, ask before applying there.
2. **Pushed branch.** If the worktree's branch is on the remote (an open PR, say), bringing it
   back turns its commits into uncommitted changes on the checkout's branch. That's right for
   "let me see the whole diff". To keep working on the PR from the checkout instead, ask the
   user: they may prefer `git switch <branch>` in the checkout after the worktree is gone, or
   to stay in the worktree.
3. Dry run: `worktree-move -C <main> back <slug> --dry-run`. Check the list of paths.

## 3. Move

```bash
worktree-move -C <main> back <slug>
```

Add `--keep-worktree` to copy the work back but keep the worktree.

**If it refuses**, nothing was changed:
- the checkout has its own uncommitted changes in a path the task touches: that's someone else's
  work. Ask; don't overwrite or stash it.
- the patch doesn't apply (the checkout moved on in the same lines): rebase the worktree's branch
  on the checkout's branch first, or ask.

## 4. Carry on in the main checkout

Every read, edit and command for this task now uses the main checkout's paths. The changes are
unstaged, ready for `git diff`.

## 5. Report

The checkout's branch, the files now uncommitted there, whether the worktree was removed, the
branch that was kept (with its commit count if it had commits), and the backup path it printed.
