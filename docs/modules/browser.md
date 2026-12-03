# Browser (`roommates-browser`)

One Chrome and one Playwright MCP server, shared by every Claude Code session on the machine. Each
session drives its own window under a lease. While a session drives, the window shows a thin
orange frame and a pill with the session's title and current step, the human's mouse and keys
don't reach the page, and an orange cursor shows where the agent clicks. The human can click
**Take control** at any time and **Hand back** when done.

<p><img src="../assets/lock-closeup.png" width="49%" alt="A Demo Shop window locked by the session 'demo: checkout flow': an orange frame, a pill reading 'Claude: Adding the wool throw to the cart' with a Take control button, and the orange cursor and ring on an Add to cart button"> <img src="../assets/human-control.png" width="49%" alt="The same window after Take control: the pill is green and reads 'You have control' with a Hand back button, and the person's own pointer is on the page"></p>

*Left, a window while its session drives: the frame, the pill with the session's step, the
cursor mid-click. Right, the same window after the person clicked Take control. Both are frames
from the demo recording ([`scripts/record-demo/`](../../scripts/record-demo/README.md)), where a
script stands in for the session.*

It builds on `@playwright/mcp` (pinned to 0.0.86), which already has the HTTP transport, CDP
attach, init scripts and the devtools tools. What it adds is what only matters when several
sessions share one visible browser with a person watching it.

| Piece | What it is |
|---|---|
| `browser-up` | Starts the dedicated Chrome (own profile, CDP port, rendering flags), or checks it. |
| `browser-mcp` | Installs the pinned `@playwright/mcp` and runs the one shared HTTP server. |
| `browser-lock` | The agent's side: `lock`, `unlock`, `say`, `stop`, `status`, `leases`, `window`. |
| `browser/overlay.js` | Runs in every page, in an isolated world page scripts can't reach: frame, pill, shield, cursor. |
| `browser/init-page.js` | Runs in the MCP process (`--init-page`): loads the overlay, tells pages their state, lets the agent's input through. |
| `browser/cdp.mjs` | The small CDP client `browser-lock` uses to open and close windows. |
| SessionEnd hook | Frees the window when a session ends. |
| `browser` skill | The driving rules, in short. |
| `.mcp.json` | Points every session at `http://localhost:${ROOMMATES_BROWSER_MCP_PORT:-18510}/mcp`, with a 2-minute call timeout. |

The tools should show up in a session as `mcp__plugin_roommates-browser_browser__browser_*`
(`/mcp` lists them).

## Setup

You need Python 3.9+, Node 22+ (`browser-lock` uses Node's built-in WebSocket) and Chrome or
Chromium.

Install the plugin from the roommates marketplace (see the README), then:

```bash
browser-up                 # start the dedicated Chrome
browser-mcp --install      # install the pinned @playwright/mcp (once)
roommates services install browser-mcp  # run it as a user service (or run `browser-mcp` in a terminal)
roommates doctor           # runs this plugin's doctor.py among the others
```

Then, in a session: "open http://localhost:5173 in the browser and check the signup form".

Settings go in `[browser]` in `~/.config/roommates/config.toml`; every key and its default is in
`plugins/roommates-browser/config.example.toml`. If you change `mcp_port`, also export
`ROOMMATES_BROWSER_MCP_PORT` with the same value for Claude Code, since `.mcp.json` reads that
variable; `doctor` warns when they differ.

### Linux

`browser-up` looks for `google-chrome`, `google-chrome-stable`, `chromium` and
`chromium-browser` on `PATH`, skipping a snap-packaged Chromium (Ubuntu's `chromium-browser` is a
launcher for one, and a snap can't use a profile in a hidden folder), or uses `[browser] chrome`.
With no display (`DISPLAY` and `WAYLAND_DISPLAY` unset) it refuses to start a windowed Chrome and
says to use `--headless`; when Chrome dies at once over its sandbox (some containers), the error
points at `chrome_args = ["--no-sandbox"]`. The profile lives in
`~/.local/share/roommates/chrome-profile`. Chrome 136 and later refuse `--remote-debugging-port`
on your default profile, which is one more reason the profile is a dedicated one.

### macOS

It looks in `/Applications/Google Chrome.app`, `~/Applications/Google Chrome.app` and
`/Applications/Chromium.app`. **Untested**: nothing here has been run on a Mac.

### WSL2

By default `browser-up` starts **Windows** Chrome through `powershell.exe Start-Process`, with a
Windows-side profile in `%LOCALAPPDATA%\roommates\chrome-profile`, because Windows Chrome is what
you see on your screen. For the CDP port and the MCP to reach it, WSL must be able to open
Windows' `localhost:9222`. That works with mirrored networking (`networkingMode=mirrored` in
`%UserProfile%\.wslconfig`) or a `netsh interface portproxy` rule; with the default NAT
networking it doesn't, and `browser-up` times out saying so. Set `wsl_use_linux_chrome = true` to
run a Linux Chrome under WSLg instead.

Windows Chrome from WSL2 has been driven from a live Claude Code session through the installed
plugin, with Windows' localhost reachable from WSL: `lock`, its own window, `say`, navigate,
click, a screenshot without the overlay, `stop`. **Untested**: Linux Chrome under WSLg. The tests
and benchmarks below ran inside WSL2 against Playwright's Linux Chromium, headless.

## The rules, and the gotcha behind each

### One server for every session

**Gotcha**: each session that registers its own Playwright MCP over stdio starts its own Node
process and its own attach to the browser. Five sessions cost five servers.

**How**: `browser-mcp` runs one server over HTTP on localhost and the plugin's `.mcp.json` points
every session at it. Each session still gets its own MCP session (its own current tab). Measured
with `bench/browser/mcp-memory.mjs` (method in `bench/browser/results.md`): one stdio server is
about 133 MB, so five sessions cost 663 MB; one shared server with five clients is 140 MB.

`browser-mcp` logs every Playwright API call (`DEBUG=pw:api`) to stderr, so when a call hangs,
`journalctl --user -u roommates-browser-mcp --since -10min | grep pw:api | tail` shows the last
step that started and never returned.

**Off**: disable the plugin.

### A window per session, and select your own tab first

**Gotcha**: a new or reconnected MCP connection's current tab is the first one Chrome lists:
usually another session's or yours. A session that calls `browser_navigate` straight away
navigates someone else's tab. And `browser_tabs select` on another window's tab brings it to the
front of that window, so the tab that was there goes to the background and stops rendering.

**How**: `browser-lock lock` opens a new window for the session through CDP
(`Target.createTarget` with `newWindow: true`) with a marker tab titled
`roommates: <session title> [<key>]`, and records a lease. It prints the instruction to run
`browser_tabs list` and `select` that tab before anything else. The session title comes from
the session's transcript (its last `custom-title`), or `--title`, or the session key. When the
window already exists, `lock` reuses it and puts the marker back on its tab for 60 s so `list`
can find it. `browser-lock leases` shows every live lease with its title, state, step and start
time; `browser-lock window` names this session's marker.

### Leases that die with the session

**Gotcha**: a session crashes, or its terminal is closed, and its window stays open and locked
forever. Or Chrome restarts, a lease still names window 7, and a new window that happens to get
id 7 is treated as that session's.

**How**: a lease is a JSON file in `~/.local/state/roommates/browser/` naming the session's
process and that process's start time (the shared lease helper; pid reuse can't fool it). The
SessionEnd hook runs `browser-lock stop` in the background when a session ends. If it never runs,
the next `lock` from any session sweeps leases whose process is gone and closes their windows.
Each lease also records Chrome's own id (from `/json/version`), so after a Chrome restart `lock`
opens a fresh window instead of trusting a window id. `stop` never closes Chrome's last window
(that would quit Chrome); it blanks it instead.

**Off**: `[hooks] browser-session-end = false` or `ROOMMATES_DISABLE=browser-session-end` turns
off the hook; sweeps still happen on `lock`.

### The lock: the human can watch but not click by accident

**Gotcha**: you glance at a window an agent is driving, click into it to read something, and
your click lands in the middle of its run: a menu closes, focus moves, the text you type ends up
in its form field.

**How**: while the lease is `locked`, the overlay keeps the human's input from the page in two
layers. Capture-phase listeners on `window`, added before any page script runs, cancel every
trusted mouse, pointer, wheel, touch, key, `beforeinput`, paste and drop event. A transparent
shield element over the viewport takes hit-testing, so hovering, clicking into iframes and
dragging don't reach the page either. A blocked click turns the pill yellow for a moment with
"Take control to use it".

Both kinds of input are trusted events, so the overlay can't tell the agent's from the human's
by looking at them. Instead `init-page.js` wraps Playwright's input methods in the MCP process
(`click`, `dblclick`, `tap`, `fill`, `clear`, `type`, `press`, `pressSequentially`, `check`,
`uncheck`, `setChecked`, `selectOption`, `hover`, `dragTo`, `dragAndDrop`, `setInputFiles` on
`Locator`, `Page`, `Frame` and `ElementHandle`, and every method of `Mouse`, `Keyboard` and
`Touchscreen`). For the length of each call it holds a **pass** on that page: one CDP
`Runtime.evaluate` before the call (awaited) and one after (not awaited). The pass is reference
counted, so a `Locator.click` that calls `Frame.click` costs one round trip, renewed every second
while the call runs, and expires by itself after 3 s, so a crashed MCP can't leave the page open.

The page learns its state from the MCP process, not from anything it can read itself: the init
page maps each page to its window (`Browser.getWindowForTarget`), the window to a lease, and
pushes `{state, title, say}` into the page, with a heartbeat every 2 s. If the heartbeat stops
for 6 s (the MCP died, or every session disconnected), the page turns itself off: nothing drawn,
nothing blocked.

**Off**: `browser-lock unlock` hands the window to the human and keeps the lease; the pill's
**Take control** does the same from the page. After the human takes control, `browser-lock lock`
refuses until they click **Hand back** (or the agent passes `--take` because they asked it to).

#### Evidence for the design

The design was settled by experiment in headless Chromium. Apart from the first probe and the
no-hole comparison, the tests in `tests/browser/` repeat each of these with the pinned
`@playwright/mcp` and `playwright-core` 1.66.0-alpha (both pinned in `tests/browser/package.json`).

- **Ignoring input at the browser level is out.** A first probe (Playwright 1.65): with CDP
  `Input.setIgnoreInputEvents` on, Playwright's `click` reports success but never reaches the
  page, and `press` is dropped too; only `fill` got through. It blocks the agent as surely as the
  human.
- **A page-level shield without a pass blocks Playwright, mostly silently.** With the shield up
  and no pass: `locator.click()` times out on
  `<roommates-overlay> intercepts pointer events`, and `fill()`, `keyboard.press()` and
  `mouse.click()` return success while nothing reaches the page. That's why the wrapper exists,
  and why a failed wrapper turns the lock off rather than leaving a shield up
  (`e2e.test.mjs`: "blocks Playwright too when no pass is held").
- **With the pass, every MCP input tool lands on a locked page.** `mcp.test.mjs` drives the real
  server over HTTP: `browser_click` (single and double), `browser_type` (with and without
  `slowly`), `browser_press_key`, `browser_fill_form` (textbox, checkbox, combobox),
  `browser_select_option`, `browser_hover`, `browser_drag` and `browser_run_code_unsafe` (click,
  key, wheel) all land, while raw CDP input sent to the same page by another client, standing in
  for the human, doesn't. No tool needed a fallback.
- **The shield keeps a 2 px hole under the agent's mouse.** Chrome re-checks hover after layout,
  so when the shield comes back after a hover, a CSS `:hover` menu the agent opened would close at
  once. A copy of the overlay without the hole, tried once by hand, hid the menu item right
  after `locator.hover()`; with the hole it stays visible (`e2e.test.mjs` checks the latter). A
  human click that lands exactly on that hole is still cancelled by the window listeners.
- **The timing fallback is for the cursor only.** Telling the agent by timing (one isolated
  mouse move, then a press at the same point) can't open the shield in time, because Playwright
  checks the hit target with `elementsFromPoint` before it sends any event. So if the wrapper
  isn't loaded, the lock is visual only, and the cursor falls back to timing.

#### What the lock doesn't cover

- **Your input during the agent's action.** For the length of each wrapped call (usually tens
  of milliseconds, up to the action's timeout while Playwright waits for an element) the shield
  is down, and a click you make in that moment lands.
- **The scrollbar.** Dragging the page's scrollbar isn't an event the page can cancel.
- **Keys into an iframe the agent focused.** The window listeners live in the top frame; key
  events go to whichever frame has focus. You can't click into an iframe while locked, but if the
  agent left focus inside one, your keys go there.
- **The browser's own UI.** Tabs, the address bar and DevTools work as usual.
- **The top layer.** A native modal `<dialog>`, a popover or fullscreen element sits above any
  z-index, so it covers the pill and isn't shielded.
- **Pages that were open before the MCP attached.** The overlay goes into each new document
  before its scripts run; a document already loaded gets it late. Its own window listeners,
  registered before ours, see input first; the shield element still blocks clicks.
- **CSS `:hover` from your own mouse.** Chrome tracks one mouse position. Moving your mouse over
  a locked window moves hover to the shield, which can close a hover-only menu the agent opened.
- **A hostile page, only in part.** The overlay, its API and its binding to the MCP process run
  in an isolated world (CDP `Page.addScriptToEvaluateOnNewDocument` with a `worldName`), which
  shares the DOM with the page but none of its JavaScript. So page script can't read the
  session's title or step, unlock the window or press **Take control** (the pill only counts
  trusted input). Nor can it grow the pill-position file: the MCP process takes the origin from
  the page's URL, accepts only positions between 0 and 1 in a message under 1 KB, keeps the 200
  most recently moved origins, and writes the file at most every half second. What a page can
  still do: remove or cover the overlay's element (it comes back within 2 s, and the window
  listeners that block input don't depend on it), see that a `roommates-overlay` element
  exists and so tell it's being driven, open a top-layer element over the pill, and anything
  else a page can do to its own window. The lock stops accidents; it isn't a sandbox for
  sites you don't trust.

### The pill and narration

**Gotcha**: with five windows open, you can't tell which session is in which, or what it's doing.

**How**: the pill's first line is the session title; the second is the step the agent last set
with `browser-lock say "Checking the cart total"` ("Claude: Checking the cart total"), or
"Claude is driving this window". `say` with no text clears it, and a new window starts empty. The
pill is draggable; its position is remembered per origin by the MCP process (in
`~/.local/state/roommates/browser-pill.json`, never in the page's storage), and its reset button
or a right-click puts it back at the top centre. The pill and frame live in a closed shadow root
under `<html>`, marked `aria-hidden`, so they stay out of `browser_snapshot`, and they're created
after the page's `load` event (or 1.5 s after DOMContentLoaded), not while it hydrates.

### The action cursor

**Gotcha**: watching a run, you can't see where the agent clicked, especially for clicks that
change nothing visible. Playwright's own `browser_video_show_actions` overlay shows it, but waits
about 500 ms before every action.

**How**: an orange arrow glides to each point the agent's mouse goes to, an orange ring marks
each press, and a field that `fill()` focuses gets an orange outline. It only listens to events,
so it never delays an action, and it fades within about a second. It draws only while the window
is locked, and only for input inside a pass, which is the agent's for sure; without the wrapper it
tells the agent's input from yours by timing, as above. Keyboard-only actions draw nothing (the
pill's step covers those). It's skipped in iframes.

**Off**: `[browser] action_cursor = false`, or `<html data-roommates-cursor="off">` in one page.

### Screenshots stay clean

**Gotcha**: an in-page overlay shows up in the agent's screenshots.

**How**: `page.screenshot`, `locator.screenshot` and `elementHandle.screenshot` are wrapped too:
the overlay hides for the length of the call. The test compares the corner of a locked page's
screenshot with the same page in a window nobody leased: byte for byte equal, while a raw CDP
capture of the locked page shows the frame. Videos (`browser_start_video`) do show the overlay
and cursor, which is what you want in a recording.

### Rendering flags

**Gotcha**: Chrome stops rendering a window that is covered or minimised, or when the displays
sleep: the page reads `hidden`, `requestAnimationFrame` stops, animations and smooth scrolls
stall, and CDP key presses get dropped. A run that works while you watch freezes when you put
another window over it.

**How**: `browser-up` starts Chrome with `--disable-features=CalculateNativeWinOcclusion`,
`--disable-backgrounding-occluded-windows`, `--disable-renderer-backgrounding` and
`--disable-background-timer-throttling`. If Chrome is already running on the CDP port,
`browser-up` checks its command line (`ps`, or `Get-CimInstance` for Windows Chrome) and warns
when the flags are missing, with how to restart it.

### Short timeouts in run-code calls

**Gotcha**: code passed to `browser_run_code_unsafe` inherits Playwright's 30 s default, so one
selector that matches nothing stalls the call for half a minute. (The MCP's own tools already use
a 5 s action timeout.)

**How**: the init page sets the context's defaults to 8 s for actions and 30 s for navigation
(`action_timeout_ms`, `navigation_timeout_ms`).

### Calls that never return

**Gotcha**: the MCP's own setup for a call (CDP attach, the init page, bringing the tab to the
front) has no timeout. A tab that blocks CDP attach holds the call open, and every later call
from that session queues behind it.

**How**: `.mcp.json` sets `"timeout": 120000`, so Claude Code gives up on a call that has sent
nothing back for 2 minutes. To find the step that hung, the service logs each Playwright call's
start and end: `journalctl --user -u roommates-browser-mcp --since -10min | grep pw:api`.

## Robustness

Each of these is a test in `tests/browser/e2e.test.mjs` or `mcp.test.mjs`:

- **MCP restart**: when the MCP connection goes away, the page turns itself off within 6 s and
  the human's clicks land; when a connection comes back, the page is locked again and the agent's
  clicks land.
- **Chrome restart**: a lease from the old Chrome is never matched to a new window (Python tests,
  with a fake CDP helper).
- **A window the human closed**: the next `lock` opens a new one.
- **Two or three sessions locking at once**: each gets its own window (the lease directory's
  lock serialises them).
- **A dead session**: its lease is swept and its window closed by the next `lock`.
- **Chrome's last window**: `stop` blanks it instead of quitting Chrome.
- **Two MCP connections seeing one pill click**: both get the click (CDP bindings reach every
  session that added them); the lease flips to `unlocked` by the human, and the other session's
  lease is untouched. Repeats within 1.5 s are dropped.

## Cost per action

Measured with `bench/browser/action-latency.mjs` (method in `bench/browser/results.md`): the
round trip that lifts the shield is about 1 ms; `fill()` takes 0.5 to 3 ms longer while locked;
a click takes between 0 and 16 ms longer depending on whether it lands on 2 or 3 frames; and the
MCP's `browser_click`, which takes about 540 ms, takes 18 to 32 ms longer.

## Testing

```bash
uv run --no-project --with pytest python -m pytest -q tests/browser            # CLIs, hook, doctor
(cd tests/browser && npm install && node --test --test-concurrency=1 e2e.test.mjs mcp.test.mjs)
```

The Node tests need Playwright's Chromium (`npx playwright install chromium`) and skip with a
message without it. They launch it headless with a temp profile on a free port; they never touch
another Chrome. The human is simulated by raw CDP `Input.*` events from a second connection.

The demo recording (`scripts/record-demo/`) adds what the tests don't: a headed Chromium under
Xvfb, three processes each holding its own lease and MCP connection, and real X input from
`xdotool` for the person (a blocked click, **Take control**, scrolling, **Hand back**).

**Not tested**: macOS; Linux Chrome under WSLg; a physical mouse and keyboard on a real desktop
(the tests use CDP input, the recording `xdotool`); the launchd service; how `browser_annotate`
and the Playwright dashboard behave with the lock on.
