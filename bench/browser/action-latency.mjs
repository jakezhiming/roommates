// Added latency per action from roommates' input wrapper and overlay.
//
// One headless Chromium, one local fixture page, roommates loaded the way the MCP loads it
// (init-page.js for every page, which loads overlay.js). The page's window is leased by
// browser-lock, and the bench switches between two states of that same page:
//   locked     the lease is there: the overlay is drawn and every action lifts and restores the
//              shield (one awaited CDP round trip, one that isn't awaited)
//   no lease   the lease file is moved aside: nothing is drawn and the wrapper skips the round
//              trip, which is what the page costs without roommates
// in alternating blocks of 10 actions, so drift and headless Chromium's frame alignment (single
// actions land on either 2 or 3 frames, ~34 or ~50 ms) hit both states alike.
//
// Measured at two levels: Playwright's locator.click() and locator.fill() over CDP, and the MCP
// tool browser_click through the real pinned @playwright/mcp over HTTP (which also waits for the
// page to settle and returns a snapshot, so it is slower overall).
//
//   (cd tests/browser && npm install) && node bench/browser/action-latency.mjs [blocks]
import { spawn } from 'node:child_process';
import { renameSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import {
  HERE, INIT_PAGE, WORLD, browserLock, findChromium, fixtureServer, freePort, launchChromium, mcpClient, overlayEval, pageForTarget,
  rawPage, readLease, sleep, tempEnv, waitFor,
} from '../../tests/browser/helpers.mjs';

const BLOCKS = Number(process.argv[2] || 6); // per state; 10 actions per block (5 for MCP)
const SESSION = 'bench000-0000-4000-8000-000000000000';
const KEY = SESSION.slice(0, 8);
const MCP_CLI = join(HERE, 'node_modules', '@playwright', 'mcp', 'cli.js');

const median = (xs) => { const s = [...xs].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
const p90 = (xs) => { const s = [...xs].sort((a, b) => a - b); return s[Math.floor(s.length * 0.9)]; };

const exe = findChromium();
if (!exe) {
  console.error('no Chromium found: run `npx playwright install chromium` in tests/browser');
  process.exit(1);
}
const chrome = await launchChromium(exe);
const fx = await fixtureServer();
const E = tempEnv(chrome.port);
for (const k of ['HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'ROOMMATES_BROWSER_LEASES',
  'ROOMMATES_BROWSER_CDP_URL', 'ROOMMATES_PYTHON']) process.env[k] = E.env[k];
const leaseFile = join(E.env.ROOMMATES_BROWSER_LEASES, `${KEY}.json`);

// Switch the page between "locked" and "no lease" without touching the window.
async function setState(state, read) {
  if (state === 'no lease') renameSync(leaseFile, `${leaseFile}.aside`);
  else renameSync(`${leaseFile}.aside`, leaseFile);
  const want = state === 'locked' ? 'locked' : 'off';
  await waitFor(async () => (await read()) === want, { timeout: 5000, what: `state ${want}` });
  await sleep(100);
}

async function blocks(read, perBlock, actions) {
  const out = { locked: {}, 'no lease': {} };
  for (const name of Object.keys(actions)) { out.locked[name] = []; out['no lease'][name] = []; }
  let current = 'locked';
  for (let b = 0; b < BLOCKS * 2; b++) {
    // ABBA order: locked, no lease, no lease, locked, ...
    const state = [0, 3].includes(b % 4) ? 'locked' : 'no lease';
    if (state !== current) { await setState(state, read); current = state; }
    for (const [name, fn] of Object.entries(actions)) {
      await fn(-1); // one untimed warm-up per block
      for (let i = 0; i < perBlock; i++) {
        const t = performance.now();
        await fn(i);
        out[state][name].push(performance.now() - t);
      }
    }
  }
  if (current !== 'locked') await setState('locked', read);
  return out;
}

const rows = [];
try {
  // ---- Playwright API ----------------------------------------------------------------------
  const { chromium } = createRequire(join(HERE, 'package.json'))('playwright-core');
  const initPage = createRequire(import.meta.url)(INIT_PAGE).default;
  const browser = await chromium.connectOverCDP(chrome.url);
  const ctx = browser.contexts()[0];
  ctx.on('page', (p) => initPage({ page: p }));
  await Promise.all(ctx.pages().map((p) => initPage({ page: p })));
  if (browserLock(E.env, SESSION, 'lock').code !== 0) throw new Error('lock failed');
  const page = await pageForTarget(ctx, readLease(E.env, KEY).target);
  await initPage({ page });
  await page.goto(`${fx.url}/page.html`);
  const read = () => overlayEval(page, 'window.__roommates?.info().state');
  await waitFor(async () => (await read()) === 'locked', { what: 'locked' });
  const cdp = await ctx.newCDPSession(page);
  const { frameTree } = await cdp.send('Page.getFrameTree');
  const { executionContextId: contextId } = await cdp.send('Page.createIsolatedWorld', { frameId: frameTree.frame.id, worldName: WORLD });
  const rt = [];
  for (let i = 0; i < 50; i++) {
    const t = performance.now();
    await cdp.send('Runtime.evaluate', { expression: 'window.__roommates.hold("bench", "pass", 1)', contextId });
    rt.push(performance.now() - t);
  }
  const api = await blocks(read, 10, {
    'Playwright `locator.click()`': () => page.locator('#btn').click(),
    'Playwright `locator.fill()`': (i) => page.locator('#field').fill(`value ${i}`),
  });
  for (const name of Object.keys(api.locked)) rows.push([name, api['no lease'][name], api.locked[name]]);
  const clicks = Number(await page.locator('#clicks').textContent());
  await browser.close();
  console.error(`api done: ${clicks} clicks landed; shield round trip median ${median(rt).toFixed(2)} ms`);

  // ---- MCP browser_click ---------------------------------------------------------------------
  const port = await freePort();
  const server = spawn(process.execPath, [MCP_CLI, '--port', String(port), '--host', 'localhost', '--cdp-endpoint', chrome.url,
    '--caps', 'devtools', '--init-page', INIT_PAGE, '--output-dir', join(E.home, 'mcp-output')],
  { env: E.env, stdio: 'ignore' });
  try {
    const url = `http://localhost:${port}/mcp`;
    for (let i = 0; i < 100 && !(await fetch(url).then(() => true, () => false)); i++) await sleep(100);
    const c = await mcpClient(url, 'bench');
    const list = (await c.call('browser_tabs', { action: 'list' })).text.split('\n');
    const line = list.find((l) => l.includes(readLease(E.env, KEY).marker) || l.includes('fixture: form'));
    await c.call('browser_tabs', { action: 'select', index: Number(line.match(/(\d+)/)[1]) });
    const human = await rawPage(chrome.url, readLease(E.env, KEY).target); // page scripts can't see the overlay
    const evalState = () => human.overlay('window.__roommates?.info().state');
    await waitFor(async () => (await evalState()) === 'locked', { what: 'locked (MCP)' });
    const mcp = await blocks(evalState, 5, { 'MCP `browser_click`': () => c.call('browser_click', { target: '#btn', element: 'Press me' }) });
    rows.push(['MCP `browser_click`', mcp['no lease']['MCP `browser_click`'], mcp.locked['MCP `browser_click`']]);
    await c.close();
    human.close();
  } finally {
    server.kill();
  }
  console.error(`raw CDP round trip to lift the shield: median ${median(rt).toFixed(2)} ms, p90 ${p90(rt).toFixed(2)} ms (50 runs)`);
  console.log('| Action | Runs per state | No lease: median / p90 (ms) | Locked: median / p90 (ms) | Added (median, ms) |');
  console.log('|---|---:|---:|---:|---:|');
  for (const [name, a, b] of rows) {
    console.log(`| ${name} | ${a.length} | ${median(a).toFixed(1)} / ${p90(a).toFixed(1)} | ${median(b).toFixed(1)} / ${p90(b).toFixed(1)} | ${(median(b) - median(a)).toFixed(1)} |`);
  }
} finally {
  browserLock(E.env, SESSION, 'stop');
  await fx.close();
  await chrome.close();
  E.cleanup();
}
