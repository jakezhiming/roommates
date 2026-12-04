// End-to-end tests for the lock, pill and cursor, in a real headless Chromium.
//
// The agent is a Playwright connection over CDP with init-page.js called for every page, exactly
// as @playwright/mcp loads it (the init page puts overlay.js into each page's isolated world). The human is a raw
// CDP client sending Input.* events, which no Playwright wrapper sees. Windows and leases come
// from the real browser-lock CLI (and its cdp.mjs helper).
//
//   cd tests/browser && npm install && node --test e2e.test.mjs
import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import { after, before, describe, it } from 'node:test';
import { promisify } from 'node:util';
import {
  INIT_PAGE, LOCK_CLI, PYTHON, bounded, browserLock, center, findChromium, fixtureServer, launchChromium, overlayEval, overlayInfo,
  pageForTarget, rawPage, readLease, sleep, tempEnv, waitFor,
} from './helpers.mjs';

const exe = findChromium();
const require = createRequire(import.meta.url);
let chromium;
try {
  ({ chromium } = require('playwright-core'));
} catch {}
const skip = !exe ? 'no Chromium found: run `npx playwright install chromium` or set ROOMMATES_TEST_CHROME'
  : !chromium ? 'playwright-core is not installed: run `npm install` in tests/browser' : false;

const A = 'aaaaaaaa-0000-4000-8000-000000000001';
const KEY_A = 'aaaaaaaa';

describe('lock, pill and cursor in a real browser', { skip }, () => {
  let chrome, fx, E, agent, ctx, initPage, page, human, other;
  const errors = [];
  const ENV_KEYS = ['HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'ROOMMATES_BROWSER_LEASES',
    'ROOMMATES_BROWSER_CDP_URL', 'ROOMMATES_PYTHON', 'ROOMMATES_BROWSER_ACTION_TIMEOUT_MS'];
  const savedEnv = {};

  const seen = () => page.evaluate(() => ({ ...window.seen }));
  const clicks = async () => Number(await page.locator('#clicks').textContent());
  const connectAgent = async () => {
    const b = await chromium.connectOverCDP(chrome.url);
    const c = b.contexts()[0];
    c.on('page', (p) => initPage({ page: p }));
    c.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
    c.on('weberror', (e) => errors.push(String(e.error())));
    await Promise.all(c.pages().map((p) => initPage({ page: p })));
    return { b, c };
  };

  before(async () => {
    chrome = await launchChromium(exe);
    fx = await fixtureServer();
    E = tempEnv(chrome.port, { ROOMMATES_BROWSER_ACTION_TIMEOUT_MS: '2000' });
    // init-page.js reads its settings from the environment when it loads (put back in after()).
    for (const k of ENV_KEYS) {
      savedEnv[k] = process.env[k];
      process.env[k] = E.env[k];
    }
    initPage = require(INIT_PAGE).default;
    ({ b: agent, c: ctx } = await connectAgent());
    const r = browserLock(E.env, A, 'lock', '--title', 'demo: checkout flow');
    assert.equal(r.code, 0, r.out);
    assert.match(r.out, /roommates: demo: checkout flow \[aaaaaaaa\]/);
    const lease = readLease(E.env, KEY_A);
    page = await pageForTarget(ctx, lease.target);
    await initPage({ page }); // the MCP waits for this before it navigates a tab
    await page.goto(`${fx.url}/page.html`);
    await waitFor(async () => (await overlayInfo(page))?.drawn, { what: 'the overlay to draw' });
    human = await rawPage(chrome.url, lease.target);
    // The same fixture in a window nobody leased, for comparisons.
    const { targetId } = await human.send('Target.createTarget', { url: `${fx.url}/page.html`, newWindow: true });
    other = await pageForTarget(ctx, targetId);
    await other.waitForLoadState('load');
  });

  after(async () => {
    human?.close();
    await bounded('disconnecting Playwright', () => agent?.close());
    await bounded('closing the fixture server', () => fx?.close());
    await bounded('closing Chromium', () => chrome?.close(), 15000);
    E?.cleanup();
    for (const [k, v] of Object.entries(savedEnv)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  });

  it('draws the frame and pill with the session title while locked', async () => {
    const info = await overlayInfo(page);
    assert.equal(info.state, 'locked');
    assert.equal(info.shield, true);
    assert.equal(info.wrapped, true);
    assert.equal(info.title, 'demo: checkout flow');
    assert.ok(info.pill && info.pill.width > 100, JSON.stringify(info.pill));
  });

  it('keeps the human\'s mouse, keys and wheel from the page while locked', async () => {
    const btn = await center(page, '#btn');
    await human.click(btn.x, btn.y);
    await page.locator('#field').click(); // the agent puts focus in the field
    // The pass ends with a message the agent's connection sends after the action returns; the
    // human's input travels on another connection, so wait for the shield like a human would.
    await waitFor(async () => (await overlayInfo(page)).shield, { what: 'the shield after the agent\'s click' });
    await human.key('xyz');
    await human.insertText('pasted');
    await human.wheel(300, 300, 400);
    await sleep(200);
    const s = await seen();
    assert.equal(await clicks(), 0);
    assert.equal(s.mousedown, 1, 'only the agent\'s own click reached the page');
    assert.equal(s.keydown, 0);
    assert.equal(s.wheel, 0);
    assert.equal(await page.locator('#field').inputValue(), '');
    assert.equal(await page.evaluate(() => scrollY), 0);
    assert.ok((await overlayInfo(page)).blocked > 0);
  });

  it('lets wrapped Playwright actions through: click, fill, press, type, select, check, hover, drag, mouse, keyboard', async () => {
    await page.locator('#btn').click();
    assert.equal(await clicks(), 1);
    await page.locator('#field').fill('Ada');
    await page.locator('#field').press('End');
    await page.locator('#field').pressSequentially('!');
    assert.equal(await page.locator('#field').inputValue(), 'Ada!');
    await page.locator('#notes').fill('line one');
    await page.keyboard.type(' two');
    assert.equal(await page.locator('#notes').inputValue(), 'line one two');
    await page.locator('#size').selectOption('l');
    assert.equal(await page.locator('#size').inputValue(), 'l');
    await page.locator('#agree').check();
    assert.equal(await page.locator('#agree').isChecked(), true);
    await page.locator('#btn').dblclick();
    assert.equal(await clicks(), 3);
    const btn = await center(page, '#btn');
    await page.mouse.click(btn.x, btn.y);
    assert.equal(await clicks(), 4);
    await page.locator('#drag').dragTo(page.locator('#drop'));
    assert.equal(await page.locator('#drop').textContent(), 'dropped');
    await page.locator('#menu').hover();
    assert.equal((await seen()).mouseenter, 1);
    // The shield comes back after the hover, with a hole under the agent's mouse, so a CSS
    // :hover menu stays open instead of closing the moment the action returns.
    await waitFor(async () => (await overlayInfo(page)).shield, { what: 'the shield to come back' });
    await sleep(300);
    assert.equal(await page.locator('#item').isVisible(), true);
  });

  it('blocks Playwright too when no pass is held, which is why the wrapper exists', async () => {
    // A window with no lease: the init page holds no pass there. Force its overlay into the
    // locked state by hand and watch plain Playwright fail.
    await overlayEval(other, "window.__roommates.set({ state: 'locked', wrapped: true })");
    await assert.rejects(other.locator('#btn').click({ timeout: 800 }), /Timeout 800ms exceeded/);
    await other.locator('#field').fill('x'); // "succeeds"...
    assert.equal(await other.locator('#field').inputValue(), ''); // ...but nothing was typed
    // Playwright scrolled about looking for a clickable spot: put the page back for later tests.
    await overlayEval(other, "window.__roommates.set({ state: 'off' })");
    await other.evaluate(() => scrollTo(0, 0));
  });

  it('draws the cursor for the agent\'s clicks and fills, not for a stream of human moves', async () => {
    const before = await overlayInfo(page);
    await page.locator('#btn').click();
    await page.locator('#field').fill('Grace');
    const mid = await overlayInfo(page);
    assert.ok(mid.rings > before.rings, 'a ring for the click');
    assert.ok(mid.cursorDraws > before.cursorDraws, 'the arrow moved');
    assert.ok(mid.boxes > before.boxes, 'an outline for the field fill focused');
    const btn = await center(page, '#btn');
    await human.moveStream(10, 10, btn.x, btn.y);
    await human.press(btn.x, btn.y);
    await sleep(150);
    const end = await overlayInfo(page);
    assert.equal(end.cursorDraws, mid.cursorDraws);
    assert.equal(end.rings, mid.rings);
  });

  it('shows the step from browser-lock say', async () => {
    assert.equal(browserLock(E.env, A, 'say', 'Checking', 'the', 'form').code, 0);
    await waitFor(async () => (await overlayInfo(page)).say === 'Checking the form', { what: 'the step to show' });
  });

  it('hands the page to the human after unlock, and takes it back on lock', async () => {
    assert.equal(browserLock(E.env, A, 'unlock').code, 0);
    await waitFor(async () => (await overlayInfo(page)).state === 'unlocked', { what: 'unlocked' });
    const before = await clicks();
    const draws = (await overlayInfo(page)).cursorDraws;
    const btn = await center(page, '#btn');
    await human.click(btn.x, btn.y);
    await waitFor(async () => (await clicks()) === before + 1, { what: 'the human\'s click' });
    await page.locator('#btn').click(); // the agent's input, unlocked: no cursor
    assert.equal((await overlayInfo(page)).cursorDraws, draws);
    assert.equal(browserLock(E.env, A, 'lock').code, 0);
    await waitFor(async () => (await overlayInfo(page)).state === 'locked', { what: 'locked again' });
  });

  it('flips the lease from the pill: Take control, then Hand back', async () => {
    let info = await overlayInfo(page);
    await human.click(info.button.x + info.button.width / 2, info.button.y + info.button.height / 2);
    await waitFor(() => readLease(E.env, KEY_A)?.state === 'unlocked', { what: 'the lease to read unlocked' });
    assert.equal(readLease(E.env, KEY_A).state_by, 'human');
    await waitFor(async () => (await overlayInfo(page)).state === 'unlocked', { what: 'the page to show unlocked' });
    // The agent may not grab it back without asking.
    const refused = browserLock(E.env, A, 'lock');
    assert.equal(refused.code, 1);
    assert.match(refused.out, /human took control/);
    info = await overlayInfo(page);
    await human.click(info.button.x + info.button.width / 2, info.button.y + info.button.height / 2);
    await waitFor(() => readLease(E.env, KEY_A)?.state === 'locked', { what: 'the lease to read locked' });
    await waitFor(async () => (await overlayInfo(page)).state === 'locked', { what: 'the page to show locked' });
  });

  it('drags the pill, remembers it per origin, and resets it', async () => {
    const info = await overlayInfo(page);
    const x = info.pill.x + 14, y = info.pill.y + info.pill.height / 2; // the grip
    await human.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 });
    for (let i = 1; i <= 10; i++) await human.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: x + 20 * i, y: y + 15 * i, button: 'left', buttons: 1 });
    await human.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: x + 200, y: y + 150, button: 'left', clickCount: 1 });
    const moved = await overlayInfo(page);
    assert.ok(moved.pill.y > info.pill.y + 100, `moved down: ${info.pill.y} -> ${moved.pill.y}`);
    assert.ok(moved.reset, 'the reset button shows once moved');
    const pillFile = join(E.env.XDG_STATE_HOME, 'roommates', 'browser-pill.json');
    await waitFor(() => { try { return JSON.parse(readFileSync(pillFile, 'utf8'))[fx.url]; } catch { return null; } }, { what: 'the saved position' });
    await page.reload(); // a new document gets the remembered position from the MCP process
    await waitFor(async () => { const i = await overlayInfo(page); return i?.pill && Math.abs(i.pill.y - moved.pill.y) < 2; }, { what: 'the position after reload' });
    const r = (await overlayInfo(page)).reset;
    await human.click(r.x + r.width / 2, r.y + r.height / 2);
    await waitFor(async () => (await overlayInfo(page)).pill.y < info.pill.y + 2, { what: 'the pill back at the top' });
    assert.equal((await seen()).mousedown, 0, 'pill drags never reach the page');
  });

  it('keeps the overlay, its binding and the lease out of page scripts\' reach', async () => {
    // Page script (page.evaluate runs in the page's own world) sees neither the API nor the
    // binding, so it can't read the title, unlock itself or press Take control.
    const tried = await page.evaluate(() => {
      const out = [typeof window.__roommates, typeof window.__roommatesBrowser];
      try {
        window.__roommatesBrowser(JSON.stringify({ op: 'set', state: 'unlocked' }));
        out.push('called');
      } catch {
        out.push('no binding');
      }
      return out;
    });
    assert.deepEqual(tried, ['undefined', 'undefined', 'no binding']);
    // Nor can it press the pill with synthetic events.
    const info = await overlayInfo(page);
    const at = { x: info.button.x + info.button.width / 2, y: info.button.y + info.button.height / 2 };
    await page.evaluate(({ x, y }) => {
      const el = document.elementFromPoint(x, y);
      for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
        el.dispatchEvent(new PointerEvent(type, { bubbles: true, composed: true, clientX: x, clientY: y, button: 0 }));
      }
    }, at);
    await sleep(600);
    assert.equal(readLease(E.env, KEY_A).state, 'locked');
    assert.equal((await overlayInfo(page)).state, 'locked');
  });

  it('saves a pill position only for the page\'s real origin, in range, from a small message', async () => {
    const pillFile = join(E.env.XDG_STATE_HOME, 'roommates', 'browser-pill.json');
    const table = () => { try { return JSON.parse(readFileSync(pillFile, 'utf8')); } catch { return {}; } };
    const send = (msg) => overlayEval(page, `window.__roommatesBrowser(${JSON.stringify(JSON.stringify(msg))})`);
    await send({ op: 'pos', origin: 'https://elsewhere.example', fx: 0.25, fy: 0.75 });
    await waitFor(() => table()[fx.url]?.fx === 0.25, { what: 'the position under the page\'s own origin' });
    assert.equal(table()['https://elsewhere.example'], undefined);
    await send({ op: 'pos', fx: 5, fy: -1 }); // out of range
    await send({ op: 'pos', fx: '0.9', fy: null }); // not numbers
    await send({ op: 'pos', fx: 0.9, fy: 0.9, pad: 'x'.repeat(100000) }); // too big
    await sleep(900); // past the write delay
    assert.deepEqual(table()[fx.url], { fx: 0.25, fy: 0.75 });
    await send({ op: 'pos', fx: 0.5, fy: 0 }); // back to the top centre for the next tests
    await waitFor(() => table()[fx.url]?.fy === 0, { what: 'the position reset' });
    await waitFor(async () => (await overlayInfo(page)).reset === null, { what: 'the pill back at the top' });
  });

  it('hides the overlay from screenshots', async () => {
    await sleep(1100); // let the cursor fade
    const clip = { x: 0, y: 0, width: 60, height: 60 };
    const shot = await page.screenshot({ clip });
    // The same pixels captured around the wrapper (raw CDP) do include the orange frame...
    const raw = Buffer.from((await human.send('Page.captureScreenshot', { format: 'png', clip: { ...clip, scale: 1 } })).data, 'base64');
    assert.notDeepEqual(shot, raw);
    // ...and match the same page in a window nobody leased.
    assert.deepEqual(shot, await other.screenshot({ clip }));
  });

  it('stays out of the accessibility tree and the layout, with no console errors', async () => {
    const snap = await page.locator('html').ariaSnapshot();
    assert.doesNotMatch(snap, /Take control|Claude|demo: checkout/);
    assert.equal(await page.evaluate(() => document.querySelectorAll('body roommates-overlay').length), 0);
    const metrics = (p) => p.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight, document.body.getBoundingClientRect().height]);
    assert.deepEqual(await metrics(page), await metrics(other));
    assert.equal((await overlayInfo(other)).drawn, false, 'nothing drawn in a window without a lease');
    assert.deepEqual(errors, []);
  });

  it('fails a bad selector fast in run-code style calls (the init page\'s default timeout)', async () => {
    const t = Date.now();
    await assert.rejects(page.locator('#does-not-exist').click(), /Timeout 2000ms exceeded/);
    assert.ok(Date.now() - t < 5000);
  });

  it('stops blocking when the MCP connection goes away, and recovers when it comes back', async () => {
    await agent.close();
    const raw = (expr) => human.evaluate(expr);
    await waitFor(async () => (await human.overlay('window.__roommates.info().state')) === 'off', { timeout: 9000, what: 'the heartbeat to go stale' });
    const btn = await raw("(() => { const r = document.querySelector('#btn').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()");
    const before = Number(await raw("document.querySelector('#clicks').textContent"));
    await human.click(btn.x, btn.y);
    await waitFor(async () => Number(await raw("document.querySelector('#clicks').textContent")) === before + 1, { what: 'the human click once off' });
    ({ b: agent, c: ctx } = await connectAgent());
    page = await pageForTarget(ctx, readLease(E.env, KEY_A).target);
    await waitFor(async () => (await overlayInfo(page)).state === 'locked', { what: 'locked again after reconnect' });
    await page.locator('#btn').click();
    assert.equal(Number(await page.locator('#clicks').textContent()), before + 2);
  });
});

describe('windows and leases in a real browser', { skip }, () => {
  let chrome, E;
  const pages = async () => (await (await fetch(`${chrome.url}/json/list`)).json()).filter((t) => t.type === 'page');
  const run = promisify(execFile);
  const lockAsync = (session, extraEnv = {}) =>
    run(PYTHON, [LOCK_CLI, 'lock'], { env: { ...E.env, ...extraEnv, CLAUDE_CODE_SESSION_ID: session }, timeout: 30000 });

  before(async () => {
    chrome = await launchChromium(exe);
    E = tempEnv(chrome.port);
  });
  after(async () => {
    await bounded('closing Chromium', () => chrome?.close(), 15000);
    E?.cleanup();
  });

  it('gives two sessions locking at once two different windows', async () => {
    await Promise.all([lockAsync('bbbbbbbb-1'), lockAsync('cccccccc-1')]);
    const b = readLease(E.env, 'bbbbbbbb');
    const c = readLease(E.env, 'cccccccc');
    assert.ok(b && c);
    assert.notEqual(b.window_id, c.window_id);
    const titles = (await pages()).map((p) => p.title);
    assert.ok(titles.includes('roommates: bbbbbbbb') && titles.includes('roommates: cccccccc'), titles.join(', '));
  });

  it('opens a fresh window when the human closed the old one', async () => {
    const old = readLease(E.env, 'bbbbbbbb');
    await fetch(`${chrome.url}/json/close/${old.target}`);
    await waitFor(async () => !(await pages()).some((p) => p.id === old.target), { what: 'the tab to close' });
    const r = browserLock(E.env, 'bbbbbbbb-1', 'lock');
    assert.match(r.out, /opened a new window/);
    assert.notEqual(readLease(E.env, 'bbbbbbbb').window_id, old.window_id);
  });

  it('sweeps a dead session\'s lease and closes its window on the next lock', async () => {
    const sleeper = spawn('sleep', ['60']);
    await lockAsync('dddddddd-1', { CLAUDE_PID: String(sleeper.pid) });
    const dead = readLease(E.env, 'dddddddd');
    assert.equal(dead.pid, sleeper.pid);
    sleeper.kill();
    await new Promise((r) => sleeper.once('exit', r));
    const r = browserLock(E.env, 'cccccccc-1', 'lock');
    assert.match(r.out, /swept: dddddddd/);
    assert.equal(readLease(E.env, 'dddddddd'), null);
    assert.ok(!(await pages()).some((p) => p.id === dead.target), 'its window is closed');
  });

  it('closes the window on stop, and keeps it with --keep', async () => {
    const c = readLease(E.env, 'cccccccc');
    assert.equal(browserLock(E.env, 'cccccccc-1', 'stop').code, 0);
    assert.equal(readLease(E.env, 'cccccccc'), null);
    await waitFor(async () => !(await pages()).some((p) => p.id === c.target), { what: 'the window to close' });
    const b = readLease(E.env, 'bbbbbbbb');
    assert.equal(browserLock(E.env, 'bbbbbbbb-1', 'stop', '--keep').code, 0);
    assert.ok((await pages()).some((p) => p.id === b.target), 'kept');
  });

  it('blanks Chrome\'s last window instead of closing it', async () => {
    assert.equal(browserLock(E.env, 'eeeeeeee-1', 'lock').code, 0);
    const e = readLease(E.env, 'eeeeeeee');
    for (const p of (await pages()).filter((x) => x.id !== e.target)) await fetch(`${chrome.url}/json/close/${p.id}`);
    await waitFor(async () => (await pages()).length === 1, { what: 'only the last window left' });
    const r = browserLock(E.env, 'eeeeeeee-1', 'stop');
    assert.match(r.out, /blanked the window/);
    await waitFor(async () => (await pages())[0]?.url === 'about:blank', { what: 'the tab to go blank' });
    assert.equal((await pages()).length, 1);
  });
});
