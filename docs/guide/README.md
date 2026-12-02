# The roommates guide

This guide is for you if you run, or want to run, several Claude Code sessions at once on one
machine: a laptop, a workstation, a dev VM. It assumes you already use Claude Code and know what
a git worktree is. It doesn't assume you know anything about roommates.

By the end you'll have:

- the roommates plugins installed, one config file written, and `roommates doctor` all `ok`;
- three sessions working on one project at the same time, each in its own worktree, each with
  its own dev server on its own port;
- two of them driving one shared Chrome, each in its own window, while you watch and take over
  one window for a moment;
- a throwaway Postgres for one session, a memory guard that keeps test runs from swamping the
  machine, and a handoff from a long session to a fresh one;
- everything stopped and cleaned up afterwards.

The project you'll use is Demo Shop, the small web shop in
[`examples/demo-app/`](../../examples/demo-app/README.md). It needs only Python, runs on
localhost and holds nothing real, so you can break it freely.

## Pages

1. [Install](01-install.md): prerequisites per platform, the plugins, `/roommates:setup`, and how
   to read `roommates doctor`.
2. [A first parallel run](02-first-parallel-run.md): three sessions on Demo Shop, from start to
   cleanup.
3. [Day to day](03-day-to-day.md): recipes for the settings you'll change once you rely on it.
4. [Troubleshooting](04-troubleshooting.md): the failures I've hit and how to fix them.

Read them in order the first time. Each module has its own page under
[`docs/modules/`](../modules/) with the details: what each rule prevents, how it works and how
to turn it off.

## If you only remember one thing

Every hook has an off switch, for one session or for good:

```sh
ROOMMATES_DISABLE=heavy-cmd-guard claude    # one session; `all` turns every hook off
```

```toml
# ~/.config/roommates/config.toml
[hooks]
heavy-cmd-guard = false
```

Next: [Install](01-install.md).
