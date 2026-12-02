# Changelog

All notable changes to roommates are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0, a minor version may change
config keys or CLI flags; each such change is called out under **Changed**.

## [Unreleased]

### Added

- A marketplace with seven plugins: `roommates`, `roommates-browser`, `roommates-guards`,
  `roommates-memory`, `roommates-dev`, `roommates-sessions` and `roommates-prompt-lint`.
- The shared library (`common/roommates_common.py`), vendored into each plugin by
  `scripts/sync-common`.
- CI on Linux and macOS with Python 3.9 and 3.12: lint, tests, browser tests, plugin validation
  and a Markdown link check.
- `scripts/check` runs the same checks locally; `scripts/check-links` checks Markdown links and
  anchors.
- Demo Shop, a small local web app in `examples/demo-app/` for demos and browser tests.

[Unreleased]: https://github.com/jakezhiming/roommates/commits/main
