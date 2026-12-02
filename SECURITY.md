# Security policy

roommates runs hooks on every tool call in your Claude Code sessions, and its CLIs start, stop
and signal processes on your machine. A bug in either can do real damage, so I want to hear about
it.

## Reporting a vulnerability

Please don't open a public issue. Report it privately with GitHub's private vulnerability
reporting: the **Report a vulnerability** button on the repo's Security tab, or
[this direct link](https://github.com/jakezhiming/roommates/security/advisories/new).

Include the plugin and its version, your OS (Linux, macOS or WSL2), your Claude Code version, the
steps to reproduce, and what an attacker gets out of it. This is a one-person project, so expect
a reply in days rather than hours. Once a fix is out I'll publish the advisory and credit you
unless you'd rather I didn't.

## Supported versions

Fixes go into the latest release on the
[Releases page](https://github.com/jakezhiming/roommates/releases). Older releases don't get
security fixes; update to the latest.

## In scope

- **A hook that fails the wrong way.** Every hook should fail open: a crash, a bad config or
  garbage input lets the tool call through untouched. A hook that blocks a session when it breaks
  is a bug. The write guard is the exception and should fail closed: if it crashes, times out or
  can't parse its rules and the command still runs, that is a vulnerability.
- **Shell injection.** Any hook or CLI that builds a shell command from text it doesn't control
  (a command line, a branch or worktree name, a session title, a config value, a page title from
  the browser) in a way that runs part of that text.
- **Lease races.** Two sessions holding the same lease at once (a browser window, a dev-server
  port, a test database, a memory booking), or a sweep that frees a live session's lease, for
  example by being fooled by pid reuse.
- **Unsafe file handling** in roommates' state and config directories: following a planted
  symlink, writing outside the state directory, or creating `secrets.env` readable by others.
- **Exposed local services.** A shared server (the browser MCP, a Postgres MCP) listening on
  anything other than localhost, or a Postgres MCP set to read-only that still accepts writes.
- **The browser overlay.** A web page that can unlock, take over or read another session's window
  through the overlay or its bindings.

## Known limits (not vulnerabilities)

- **The write guard can be bypassed.** It matches the text of a Bash command against your rules.
  An agent can get around it by writing a script and running it, building the command from
  variables, or using another tool to do the same thing. It is a speed bump for honest mistakes,
  not a sandbox. Reports that it can be bypassed this way are expected; reports that it fails
  open are in scope.
- **Sessions are not isolated from each other.** roommates assumes every session on the machine
  runs as you and is trusted alike. Any process running as your user can read leases or signal
  another session's processes. If you need isolation, run agents in containers.
- **Hooks fail open by design.** A guard that is crashing protects nothing until it's fixed;
  `roommates doctor` and the hook log (`~/.cache/roommates/hooks.log`) are how you notice.
