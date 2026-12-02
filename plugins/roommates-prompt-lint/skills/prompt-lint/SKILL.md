---
name: prompt-lint
description: 'Check the size of what every Claude Code session loads (CLAUDE.md files, rules, the memory index, skill descriptions) and cut what is over budget. Use after editing CLAUDE.md, a rule, memory or a skill description, or when sessions feel slow or expensive to start.'
---

# Prompt lint

Everything in CLAUDE.md, rules without `paths:`, the memory index and every skill description is sent on every turn of every session. `prompt-budget` measures it. No model calls.

## Run it

```bash
prompt-budget            # the current project
prompt-budget --quiet    # only what is over budget or flagged
```

Exit 0 means within budget, 1 means something is over, 2 a usage or config error. If `prompt-budget` is not on PATH, run `bin/prompt-budget` from this plugin's folder.

## Read the report

- **Always loaded**: files every session in this project reads. SIZE against BUDGET; a file's size includes what it `@imports`.
- **On demand**: rules with `paths:`. They load only when Claude touches a matching file, so they don't count toward the total.
- **Skill listing**: each description (plus `when_to_use`) against its budget. Over the listing total, Claude Code drops descriptions and those skills stop being picked.
- **Findings**: warnings, each with a `fix:` line.
- Tokens are bytes / 4, an estimate.

## Cut

Work from the biggest always-loaded file down. For each rule, in order:

1. Delete it if the model already does this without being told, or if it is history (a date, a PR, why it was added).
2. Delete it if it exists elsewhere. One rule, one place; the other file names it or says nothing.
3. Move it if it matters for only one task or one part of the code: into that skill's body, a rule with `paths:`, or a reference file that a skill reads when needed.
4. Shorten what's left: imperative, exact commands, one example only where the shape is easy to get wrong.

For a skill description: say what it does and when to use it, with a few trigger phrases. Steps and conditions go in the body.

Run `prompt-budget` again and report the before and after totals. A budget can be raised per file with `[[prompt_lint.files]]` in `~/.config/roommates/config.toml`; do that only when the user agrees the content earns its place.
