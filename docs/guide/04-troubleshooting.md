# 4. Troubleshooting

Start with `roommates doctor`. Most problems below show up there as a `warn` or `fail` line that
names the fix.

## The browser tools don't connect

The agent's `browser_*` calls fail, or `/mcp` shows the `browser` server as failed. Check the
three pieces in order:

```sh
browser-up status          # is the dedicated Chrome answering on its CDP port?
browser-mcp --status       # is @playwright/mcp installed at the pinned version, and answering?
roommates services status  # is the roommates-browser-mcp service running?
```

- `down: nothing answers on http://127.0.0.1:9222`: run `browser-up`. Chrome isn't a service,
  so this is needed again after every reboot.
- `installed: no`: run `browser-mcp --install`.
- The server isn't answering: start the service (`roommates services install browser-mcp`), or
  run `browser-mcp` in a terminal and read what it prints. Its log on Linux and WSL is
  `journalctl --user -u roommates-browser-mcp`.
- You changed `[browser] mcp_port`: the plugin's MCP config reads the port from
  `ROOMMATES_BROWSER_MCP_PORT`, so export that variable with the same value before starting
  Claude Code. `doctor` warns when they differ.
- Everything is up but the session still can't see it: MCP servers load when a session starts.
  Start a new session.

If an action fails with `<roommates-overlay> intercepts pointer events`, the agent's input wasn't
recognised as its own. Usually it acted on a tab it hadn't selected: `browser-lock status`, then
`browser_tabs list` and `select` its marker tab again. More in
[browser](../modules/browser.md).

## WSL2 can't reach Windows Chrome on port 9222

`browser-up` starts Windows Chrome, then times out waiting for the CDP port. With WSL's default
NAT networking, `localhost` inside WSL isn't Windows' `localhost`. Turn on mirrored networking in
`%UserProfile%\.wslconfig` on Windows:

```ini
[wsl2]
networkingMode=mirrored
```

Run `wsl.exe --shutdown` from Windows, reopen the distro and run `browser-up` again. A
`netsh interface portproxy` rule works too. Or skip Windows Chrome: set
`wsl_use_linux_chrome = true` under `[browser]` and install a Linux Chrome; it shows up through
WSLg. Neither path has been tested beyond my own machine.

## Services won't install in WSL

`roommates services install mem-watch` (or any service) says systemd isn't running. Older WSL setups start without it. In
the distro:

```ini
# /etc/wsl.conf (needs sudo)
[boot]
systemd=true
```

Then `wsl.exe --shutdown` from Windows, reopen the distro, and run the install again. Until
then you can run what a service would run by hand: `browser-mcp` in a terminal, or
`mem-watch --dry-run` to see what a check would do.

## A heavy command was denied after waiting

The agent reports something like:

```
Memory guard: waited 100 s and `npm run build` still doesn't fit. It needs ~4.0 GB (build); RAM available is 5.1 GB, so it would leave 1.1 GB, under the 2.9 GB floor. Nothing ran.
```

That's the guard working: running it would have pushed the machine into swap. What to do:

- `mem-watch --status` to see what holds the memory. Often it's dev servers from sessions you've
  finished with: `dev-server ls`, then stop them from their sessions or with
  `dev-server stop --cwd <worktree>`.
- `stop-idle-sessions --dry-run` lists idle sessions whose memory you could get back.
- If the cost is wrong for your project (your build uses 1.5 GB, not 4), set it under
  `[memory.costs]` (see [Day to day](03-day-to-day.md#tune-the-memory-thresholds)).
- To run it anyway, for one session: `ROOMMATES_DISABLE=heavy-cmd-guard claude`.

## `roommates link` won't overwrite a file

```
skip ~/.local/bin/test-pg: exists and isn't a roommates shim (move it away, then run roommates link again)
```

`link` only replaces files it wrote itself (they carry a `# roommates-shim` header). Something
else of that name is already in `~/.local/bin`: your own script, or another tool. Look at it,
rename or move it if you don't need it, and run `roommates link` again. `roommates link --remove`
removes only roommates shims.

## Finding out what a hook did

- **A decision** (a denied, held or rewritten command) is in the session itself: the reason is
  shown with the tool call, and the agent sees it too. To watch every hook run, start Claude Code
  with `claude --debug=hooks`.
- **A hook failure** goes to `~/.cache/roommates/hooks.log`. Hooks fail open, so a crash or a
  broken config file leaves no trace in the session, only a line there:
  `tail ~/.cache/roommates/hooks.log`.
- **Try a hook by hand**: every hook reads the event as JSON on stdin, so you can feed it one, as
  in the write-guard recipe in [Day to day](03-day-to-day.md#write-a-write-guard-rule).
- Other logs, all under `~/.cache/roommates/`: `mem-watch.log`, `stop-idle-sessions.log`,
  `worktree-sweep.log`, `browser.log` (clicks on Take control and Hand back), and each dev
  server's output in `dev-servers/NAME-PORT.log`.

## Still stuck

Open an issue with the output of `roommates doctor` and what you expected. For anything that
looks like a security problem, follow [SECURITY.md](../../SECURITY.md) instead.
