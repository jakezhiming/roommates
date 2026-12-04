# Contributing

Thanks for looking. roommates is small on purpose: each rule exists because a real multi-session
problem happened, and each one should stay easy to read, test and switch off. Bug reports and
ideas go in the issue forms; security problems go through [SECURITY.md](SECURITY.md), not a public
issue. [DESIGN.md](DESIGN.md) explains how the pieces fit together.

## Run the checks

```sh
scripts/check                  # everything CI runs that can run here
scripts/check --python 3.9     # the tests under Python 3.9 as well
scripts/check --only pytest    # one step; --skip leaves steps out
```

`scripts/check` runs, in order: the shared-library drift check, `ruff check` and
`ruff format --check` (pinned version), `shellcheck` on every shell script, `pytest`, the browser
module's Node tests, `scripts/check-links` and `claude plugin validate`. A step whose tool is
missing is skipped with a note, and the summary at the end says so. CI has every tool, so a skip
here can still fail there.

What you need: Python 3.9 or newer, and [uv](https://docs.astral.sh/uv/) (it fetches pytest, ruff
and shellcheck on demand, and any Python version for `--python`). Node 22+ for the browser tests (the browser module uses Node's built-in WebSocket),
and the `claude` CLI for plugin validation.

To run one module's tests while you work:

```sh
uv run --no-project --with-requirements requirements-dev.txt python -m pytest tests/guards -n 4
uv run --no-project --with-requirements requirements-dev.txt --python 3.9 python -m pytest tests/guards
```

## The shared library

Claude Code installs each plugin by copying its folder, so plugins can't import from each other.
The shared code lives once, in `common/roommates_common.py`, and each plugin carries a copy in
`plugins/<plugin>/lib/`.

- Edit only `common/roommates_common.py`. Never edit a copy in `plugins/*/lib/`.
- Run `scripts/sync-common` and commit the original and the copies together.
- CI runs `scripts/sync-common --check` and fails when a copy has drifted.

## Code rules

- **Python, stdlib only at runtime, 3.9 or newer.** macOS still ships 3.9. Use
  `from __future__ import annotations`, no `match`, and don't import `tomllib` directly (the
  shared library has a fallback parser).
- **Bash only when it is clearly simpler**, and then bash 3.2-safe (macOS) and `shellcheck` clean.
- **No hardcoded paths, ports, hosts or user names.** Read settings with `rc.load_config()`, give
  every key a default in code, and document it in your plugin's `config.example.toml`.
- **Hooks fail open.** Wrap the logic in `rc.run_hook(name, fn)` and end the command in
  `hooks.json` with `|| true`. A broken guard must never stop a session. The one exception is the
  write guard, which fails closed (see
  [DESIGN.md](DESIGN.md#kill-switches-and-failure-modes)).
- **Every hook has a kill switch**: its name under `[hooks]` in the config, and
  `ROOMMATES_DISABLE`. `rc.hook_enabled` handles both.
- **Every CLI** has `--help` with examples and its exit codes, a `--dry-run` wherever it changes
  something, and one-line errors through `rc.die`.

## No telemetry

roommates never phones home. No analytics, no crash reports, no update checks, no "anonymous
usage stats". The only network traffic is to localhost, plus what you ask for yourself (pulling a
Docker image, installing the pinned Playwright MCP package). A change that adds any other network
call won't be merged.

## Tests

- Every hook decision and every CLI subcommand gets a test, including the failure paths.
- Hooks also get a test that garbage input fails open and that the kill switch turns them off.
- Tests never touch real resources. Point `HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME` and
  `XDG_CONFIG_HOME` at temp dirs, inject fake process tables and registries, and bind port 0
  instead of picking a port. Many people run these tests on the same laptop their agents use.
- Tests live in `tests/<module>/`, outside the plugin folders, so they never get installed.

## Adding a plugin

1. Create `plugins/<name>/.claude-plugin/plugin.json` (copy an existing one) and add the plugin to
   `.claude-plugin/marketplace.json`.
2. Run `scripts/sync-common` to vendor the shared library into `plugins/<name>/lib/`.
3. Put CLIs in `bin/` (no extension, executable), hooks in `hooks/hooks.json` plus `hooks/*.py`,
   skills in `skills/<skill>/SKILL.md`, long-running services in `services/<name>.json`.
4. Add `doctor.py` (one `ok`/`warn`/`fail` line per check, exit 1 on any `fail`) and
   `config.example.toml` (your config sections, commented, defaults shown).
5. Add tests in `tests/<module>/` and a page in `docs/modules/<module>.md`.
6. Run `scripts/check`. Its validate step runs `claude plugin validate --strict` on each plugin
   and accepts one warning: claude.ai refuses plugins with files in `bin/`, but roommates ships
   its CLIs there for Claude Code and isn't published on claude.ai. Any other warning fails.

## Docs

Each module page says what the module does and how to set it up, then gives one section per rule
or tool: the problem it prevents with one concrete example, how it works, and how to turn it off.
Plain words, no marketing. Say what hasn't been tested (a platform, a version).

A number in the docs must come from a script in `bench/` that anyone can rerun, with the method
written next to it. If there's no script, leave the number out.

## Commits and pull requests

- [Conventional commits](https://www.conventionalcommits.org/), scoped by module:
  `feat(browser): …`, `fix(memory): …`, `test(guards): …`, `docs(dev): …`, `chore: …`.
- Keep commits small and about one thing.
- The pull request template asks for **Problem**, **Design** and **Testing**. Under Testing, list
  the commands you ran and what they printed (counts, not "tests pass").
- Add a line under `Unreleased` in [CHANGELOG.md](CHANGELOG.md) for anything a user would notice.
