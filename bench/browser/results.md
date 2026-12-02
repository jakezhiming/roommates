# Browser benchmarks

Run on 2 December 2026 on a 24-core Linux laptop under WSL2 with 19.5 GB of RAM, Node 24.22,
headless Chrome for Testing 147 (Playwright's build) and `@playwright/mcp` 0.0.86. Both scripts
start their own Chromium with a temp profile on a free port, and serve a local fixture page
(`tests/browser/fixtures/page.html`). They need the test dependencies:

```bash
(cd tests/browser && npm install)
node bench/browser/mcp-memory.mjs
node bench/browser/action-latency.mjs 6
```

## Memory: one MCP server per session vs one shared server

`mcp-memory.mjs` starts N stdio `@playwright/mcp` servers (what you get when each session runs
its own), then one HTTP server with N clients. Every server attaches to the same Chromium over
CDP with the same flags (devtools caps, roommates' init script and init page), and every client
calls `browser_tabs list` so the server has really connected. After a 2 s settle it sums the
resident memory (RSS) of the server processes. Chromium is shared by both setups and not counted.

| Sessions | One stdio server per session (sum of RSS) | One shared HTTP server (RSS) | Saved |
|---:|---:|---:|---:|
| 1 | 133 MB | 135 MB | -2 MB |
| 3 | 398 MB | 139 MB | 259 MB |
| 5 | 663 MB | 140 MB | 523 MB |

Each extra session costs about 133 MB with its own server and about 1 MB with the shared one.
Two runs agreed to within 3 MB.

## Latency: what the lock adds to each action

`action-latency.mjs` loads roommates the way the MCP does and leases the page's window with
`browser-lock`. It then switches that same page between two states in alternating blocks of 10
actions (5 for the MCP tool), in ABBA order:

- **locked**: the overlay is drawn and each action lifts the shield first (one CDP round trip
  that the action waits for) and restores it after (one it doesn't wait for);
- **no lease**: the lease file is moved aside, nothing is drawn and the wrapper skips the round
  trip, which is what the page costs without roommates.

It times Playwright's `locator.click()` and `locator.fill()` over CDP (60 runs per state), and
the MCP tool `browser_click` through the real server over HTTP (30 runs per state), and reports
the median and the 90th percentile.

One run:

| Action | Runs per state | No lease: median / p90 (ms) | Locked: median / p90 (ms) | Added (median, ms) |
|---|---:|---:|---:|---:|
| Playwright `locator.click()` | 60 | 47.0 / 51.3 | 49.6 / 51.9 | 2.6 |
| Playwright `locator.fill()` | 60 | 8.8 / 10.4 | 10.5 / 13.4 | 1.8 |
| MCP `browser_click` | 30 | 539.8 / 552.2 | 565.1 / 571.5 | 25.3 |

The added median over five runs of the final code:

| Action | Added per action, lowest to highest of 5 runs |
|---|---|
| Playwright `locator.click()` | 0.2 to 16.1 ms |
| Playwright `locator.fill()` | 0.5 to 2.7 ms |
| MCP `browser_click` | 18 to 32 ms (on about 540 ms) |

The round trip that lifts the shield takes about 1.1 to 1.5 ms (median of 50). A click is
quantised to frames in headless Chromium: it takes either 2 or 3 frames, about 34 or 50 ms, and a
click while locked lands on 3 frames more often, so its median moves by either ~0 or ~16 ms from
run to run. The no-lease baseline itself moved between 34 and 50 ms across runs, and I didn't find
what tips a click from 2 frames to 3. `browser_click` also waits for the page to settle and
returns a snapshot, which is why it is ten times slower than the bare click; the lock adds about
5% to it.
