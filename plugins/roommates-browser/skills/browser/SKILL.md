---
name: browser
description: Drive the shared browser that every Claude Code session on this machine uses, in this session's own window, with the human able to watch and take over. Use for any browser work through the shared Playwright MCP (open a page, click through a local app, fill a form, take a screenshot), and before the first browser_* call of a session.
---

# Drive the shared browser

One Chrome and one Playwright MCP server are shared by every session on this machine. Each session works in its own window, under a lease, and the human watches. The tools are `mcp__plugin_roommates-browser_browser__browser_*` (load them with ToolSearch `+browser`). The reasons behind each rule are in `docs/modules/browser.md`.

## Start

1. `browser-lock lock` before any browser call, even a read-only snapshot. If it says Chrome isn't answering, run `browser-up`, then lock again.
2. `browser_tabs` `list`, then `select` the tab whose title is the marker `lock` printed (`roommates: <title> [<key>]`). A new MCP connection starts on whatever tab Chrome lists first, usually another session's or the human's.
   - If `select` fails (`Tab N not found`), the MCP reconnected: `list` again, then `select`. Never send an action after a failed `select`: it lands on tab 0.
   - Do it again after every MCP restart, and after every `lock` that opened a new window.
3. If an MCP call fails to connect, check `browser-mcp --status`; the human runs the service.

## Work

- **Stay in your window.** Open tabs only from your own tab, and never `select` another session's tab (`browser-lock leases` lists who owns what): it brings that tab to the front of its window and stalls the other session.
- **Narrate.** `browser-lock say "<step>"` at each step, in the same message as that step's first browser call (parallel tool calls), never as a turn of its own. Plain text, under ~70 characters. `say` with no text clears it.
- **One action plus its check per call.** Never block a call for minutes; send, return, then poll in calls of at most ~40 s.
- **No fixed sleeps.** Wait for the condition that means "done" (`locator.waitFor()`, `page.waitForResponse(...)`, `page.waitForURL(...)`), not "something appeared": lists render in waves. Poll until a count holds for 1 s when there is nothing better.
- **Short timeouts.** In `browser_run_code_unsafe`, actions fail after 8 s and navigation after 30 s. Fix a selector that doesn't match; don't raise the timeout to get past it.
- **One driver per session.** Helper agents share this session's MCP connection and its current tab: only one of them drives the browser at a time. For parallel checks, use separate sessions.
- **Viewport.** Over CDP, `setViewportSize` sets an emulation override, not the window size, and Playwright reapplies it on reload. To get the real window back, `browser-lock stop` then `lock` (new window; select it).
- **File chooser.** A click that opens one puts the MCP in a modal state where every other tool refuses: answer it with `browser_file_upload`. If you already called `setFiles()` in code, cancel the modal with `browser_file_upload` and no paths, or the file uploads twice. Put upload files under `~/.cache/roommates/playwright/`.
- **Real-world effects.** Never click anything that spends money, sends messages, deletes data or signs anything unless the human asked for exactly that.

## The human

- While locked, the human's mouse and keys don't reach your page; the pill shows your session's title and step. Your Playwright input still lands.
- To hand the window over (login, CAPTCHA, a QR code), run `browser-lock unlock`, tell the human, and wait for them; `browser-lock lock` takes it back.
- If the human clicked **Take control**, `browser-lock status` says so and `lock` refuses. Don't act in that window until they click **Hand back** or tell you to carry on (`lock --take`).
- An action that fails with `<roommates-overlay> intercepts pointer events` means your input wasn't recognised as yours: run `browser-lock status`, check you selected your own tab, and say so in your report.

## Finish

`browser-lock stop` closes your window and frees the lease (`--keep` leaves the window open for the human). Dev servers you started are not touched. If the session ends without it, the SessionEnd hook or the next session's `lock` cleans up.
