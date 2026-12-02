// Runs the demo inside the record-demo container (inside.sh starts it, with Chrome, the shared
// MCP and three Demo Shops already up) and records it.
//
// Three sessions (session.mjs), each its own process, lease and MCP connection, drive their own
// windows of the one Chrome, tiled 2x2 on the virtual display; the fourth tile is a terminal
// showing `browser-lock leases`. Part way through, a "human" takes control of the reports window
// with real X input (xdotool): a blocked click first, then Take control, a scroll, Hand back.
// ffmpeg records the display. Then the stills: a close-up of a locked window mid-click and the
// green "you have control" state.
//
// Writes into $DEMO_WORK: demo.mkv, tiles.png, lock-closeup.png, human-control.png, timeline.json.
import { spawn } from 'node:child_process';
import { mkdirSync, readdirSync, writeFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { rawPage, sleep, waitFor } from '../../tests/browser/helpers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const CDP = process.env.ROOMMATES_BROWSER_CDP_URL;
const MCP = process.env.DEMO_MCP_URL;
const WORK = process.env.DEMO_WORK;
const SHOPS = process.env.DEMO_SHOPS.split(' ');
const DISPLAY = process.env.DISPLAY;
const [W, H] = [1600, 1000];
const [TW, TH] = [W / 2, H / 2];

const t0 = Date.now();
const timeline = [];
const mark = (name) => { timeline.push({ name, t: (Date.now() - t0) / 1000 }); console.error(`demo: ${name}`); };

// ---------------------------------------------------------------------------------------------
// Small helpers: processes, the browser-level CDP connection, xdotool
// ---------------------------------------------------------------------------------------------

const run = (cmd, args, opts = {}) => new Promise((ok, fail) => {
  const p = spawn(cmd, args.map(String), { stdio: ['ignore', 'pipe', 'inherit'], ...opts });
  let out = '';
  p.stdout?.on('data', (d) => { out += d; });
  p.on('error', fail);
  p.on('exit', (code) => (code === 0 ? ok(out) : fail(new Error(`${cmd} ${args.slice(0, 3).join(' ')}… exited ${code}`))));
});

async function browserCdp() {
  const { webSocketDebuggerUrl } = await (await fetch(`${CDP}/json/version`)).json();
  const ws = new WebSocket(webSocketDebuggerUrl);
  await new Promise((ok, fail) => { ws.onopen = ok; ws.onerror = fail; });
  let id = 0;
  const waiting = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    const w = waiting.get(m.id);
    if (!w) return;
    waiting.delete(m.id);
    m.error ? w.fail(new Error(m.error.message)) : w.ok(m.result);
  };
  const send = (method, params = {}) => new Promise((ok, fail) => {
    const n = ++id;
    waiting.set(n, { ok, fail });
    ws.send(JSON.stringify({ id: n, method, params }));
  });
  return { send, close: () => ws.close() };
}

const xdo = (...args) => run('xdotool', args);
let pointer = { x: W - 200, y: H - 160 };
// Move the real X pointer along an eased path, the way a hand would.
async function glide(x, y, ms = 650) {
  const steps = Math.max(10, Math.round(ms / 16));
  const args = [];
  for (let i = 1; i <= steps; i++) {
    const k = i / steps;
    const e = k < 0.5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2;
    args.push('mousemove', Math.round(pointer.x + (x - pointer.x) * e), Math.round(pointer.y + (y - pointer.y) * e), 'sleep', '0.016');
  }
  await xdo(...args);
  pointer = { x, y };
}

// One frame of the display (or a region of it) as PNG.
const grab = (file, w = W, h = H, x = 0, y = 0) =>
  run('ffmpeg', ['-loglevel', 'error', '-f', 'x11grab', '-draw_mouse', '1', '-video_size', `${w}x${h}`, '-i', `${DISPLAY}+${x},${y}`, '-frames:v', '1', '-y', file]);

// ---------------------------------------------------------------------------------------------
// Sessions
// ---------------------------------------------------------------------------------------------

function startSession(spec) {
  const p = spawn('node', [join(HERE, 'session.mjs'), '--id', spec.id, '--title', spec.title, '--shop', spec.shop, '--mcp', MCP, '--plan', spec.plan], {
    stdio: ['pipe', 'pipe', 'inherit'],
  });
  const seen = [];
  const waiters = new Set();
  createInterface({ input: p.stdout }).on('line', (line) => {
    let m;
    try { m = JSON.parse(line); } catch { return; }
    seen.push(m);
    if (m.failed) console.error(`demo: ${spec.title}: ${m.failed} failed: ${m.error}`);
    for (const w of waiters) if (w.pred(m)) { waiters.delete(w); w.ok(m); }
  });
  const next = (pred, timeout = 60000) => {
    const hit = seen.find(pred);
    if (hit) { seen.splice(seen.indexOf(hit), 1); return Promise.resolve(hit); }
    return new Promise((ok, fail) => {
      const w = { pred: (m) => { if (!pred(m)) return false; seen.splice(seen.indexOf(m), 1); return true; }, ok };
      waiters.add(w);
      setTimeout(() => { if (waiters.delete(w)) fail(new Error(`${spec.title}: timed out waiting`)); }, timeout);
    });
  };
  const exited = new Promise((r) => p.once('exit', r));
  return { ...spec, p, next, exited, send: (o) => p.stdin.write(JSON.stringify(o) + '\n') };
}

const plan = async (s, name) => {
  s.send({ do: name });
  const m = await s.next((x) => x.done === name || x.failed === name, 90000);
  if (m.failed) throw new Error(`${s.title}: ${name} failed: ${m.error}`);
};

// Where a point of a page's viewport is on the screen.
async function toScreen(page, vx, vy) {
  const g = await page.evaluate('({ sx: screenX, sy: screenY, ow: outerWidth, oh: outerHeight, iw: innerWidth, ih: innerHeight })');
  const side = Math.max(0, (g.ow - g.iw) / 2);
  return { x: Math.round(g.sx + side + vx), y: Math.round(g.sy + g.oh - g.ih - side + vy) };
}
// A human click, timed for a moment no agent action is running in that page. While an action
// runs the shield and the pill let input through (that's how the agent's own clicks land), so a
// click in that moment would reach whatever is under the pill, as docs/modules/browser.md says.
async function humanClick(page) {
  await waitFor(async () => !(await overlay(page)).pass && !(await overlay(page)).pass, { timeout: 5000, interval: 10, what: 'a gap between agent actions' });
  await xdo('click', 1);
}
const centre = (r) => [r.x + r.width / 2, r.y + r.height / 2];
const overlay = (page) => page.overlay('window.__roommates.info()'); // the overlay's isolated world

// ---------------------------------------------------------------------------------------------
// The demo
// ---------------------------------------------------------------------------------------------

const SESSIONS = [
  { id: '4f2a9c1e-6b3d-4e8a-9f17-2c5d8e0a7b31', title: 'demo: checkout flow', plan: 'checkout', shop: SHOPS[0], tile: [0, 0] },
  { id: 'b7d03e58-1a9f-4c62-8e4b-5f0d2a6c9e14', title: 'demo: reports page', plan: 'reports', shop: SHOPS[1], tile: [TW, 0] },
  { id: 'e91c6a27-3f8b-4d05-a2e6-7b4c1d9f0a58', title: 'demo: cart', plan: 'cart', shop: SHOPS[2], tile: [0, TH] },
];

async function main() {
  const cdp = await browserCdp();
  await xdo('mousemove', pointer.x, pointer.y);

  // Each session locks its own window (one at a time, as sessions would), then they're tiled.
  const sessions = [];
  for (const spec of SESSIONS) {
    const s = startSession(spec);
    Object.assign(s, await s.next((m) => m.ready || m.failed, 60000));
    if (!s.ready) throw new Error(`${spec.title} did not start`);
    await cdp.send('Browser.setWindowBounds', { windowId: s.window, bounds: { windowState: 'normal' } });
    await cdp.send('Browser.setWindowBounds', { windowId: s.window, bounds: { left: spec.tile[0], top: spec.tile[1], width: TW, height: TH } });
    sessions.push(s);
  }
  const [checkout, reports, cart] = sessions;
  // Close the window Chrome started with; nobody leased it.
  const { targetInfos } = await cdp.send('Target.getTargets');
  for (const t of targetInfos.filter((x) => x.type === 'page')) {
    const { windowId } = await cdp.send('Browser.getWindowForTarget', { targetId: t.targetId });
    if (!sessions.some((s) => s.window === windowId)) await cdp.send('Target.closeTarget', { targetId: t.targetId });
  }

  // The fourth tile: every live lease, as `browser-lock leases` prints it.
  const term = spawn('xterm', ['-bg', '#1c1917', '-fg', '#e7e5e4', '-fa', 'DejaVu Sans Mono', '-fs', '9', '-b', '14', '-T', 'leases',
    '-geometry', `110x30+${TW}+${TH}`, '-e', 'bash', join(HERE, 'leases.sh')], { stdio: 'ignore' });
  const termId = (await run('xdotool', ['search', '--sync', '--class', 'xterm'])).trim().split('\n')[0];
  await xdo('windowmove', termId, TW, TH, 'windowsize', termId, TW, TH);

  // Let every page load and every pill appear before the camera starts.
  const human = await rawPage(CDP, reports.target);
  await waitFor(async () => (await overlay(human).catch(() => null))?.state === 'locked', { timeout: 15000, what: 'the reports pill' });
  await sleep(2500);

  const rec = spawn('ffmpeg', ['-loglevel', 'error', '-f', 'x11grab', '-framerate', '15', '-video_size', `${W}x${H}`, '-draw_mouse', '1',
    '-i', DISPLAY, '-c:v', 'libx264', '-preset', 'ultrafast', '-qp', '0', '-y', join(WORK, 'demo.mkv')], { stdio: ['pipe', 'inherit', 'inherit'] });
  const recDone = new Promise((r) => rec.once('exit', r));
  await sleep(800);
  mark('go');
  const runs = sessions.map((s) => plan(s, s.plan));

  // The human: a click into the locked reports window (blocked), Take control, a scroll, Hand back.
  await reports.next((m) => m.event === 'comparing', 30000);
  await sleep(1200);
  // Aim the blocked click at a table cell: if it lands in the moment an agent action holds the
  // shield down, a click on a cell changes nothing.
  const cell = await human.evaluate(`(() => {
    for (const td of document.querySelectorAll('#report-body td:nth-child(2)')) {
      const r = td.getBoundingClientRect();
      if (r.top > 220 && r.bottom < 420) return [r.x + 30, r.y + r.height / 2];
    }
    return [380, 330];
  })()`);
  const table = await toScreen(human, ...cell);
  await glide(table.x, table.y, 800);
  await sleep(150);
  await humanClick(human);
  mark('human-blocked');
  await sleep(1700);
  let b = await toScreen(human, ...centre((await overlay(human)).button));
  await glide(b.x, b.y, 600);
  await sleep(250);
  await humanClick(human);
  await waitFor(async () => (await overlay(human)).state === 'unlocked', { timeout: 5000, what: 'Take control' });
  mark('human-control');
  await sleep(900);
  await glide(table.x - 60, table.y + 40, 500);
  for (let i = 0; i < 3; i++) { await xdo('click', 5); await sleep(380); }
  await grab(join(WORK, 'tiles.png'));
  await sleep(700);
  await xdo('click', 4);
  await sleep(900);
  b = await toScreen(human, ...centre((await overlay(human)).button));
  await glide(b.x, b.y, 600);
  await sleep(250);
  await humanClick(human);
  mark('hand-back');
  await sleep(300);
  await glide(W - 220, H - 140, 700);

  await Promise.all(runs);
  mark('sessions-done');
  await sleep(1800);
  rec.stdin.write('q');
  await recDone;
  mark('recorded');

  // ---- Stills: the checkout window alone and bigger ------------------------------------------
  human.close();
  for (const s of [reports, cart]) { s.send({ do: 'quit' }); await s.exited; }
  term.kill();
  const [SW, SH] = [1280, 800];
  await cdp.send('Browser.setWindowBounds', { windowId: checkout.window, bounds: { left: 0, top: 0, width: SW, height: SH } });
  await glide(W - 120, H - 80, 300);
  await sleep(800);

  // A burst of frames around one click; keep the one where the cursor and ring show most.
  const burst = join(WORK, 'burst');
  mkdirSync(burst, { recursive: true });
  checkout.send({ do: 'closeup' });
  await checkout.next((m) => m.event === 'about-to-click');
  await run('ffmpeg', ['-loglevel', 'error', '-f', 'x11grab', '-framerate', '25', '-video_size', `${SW}x${SH}`, '-draw_mouse', '0',
    '-i', `${DISPLAY}+0,0`, '-t', '1.6', '-y', join(burst, '%02d.ppm')]);
  await checkout.next((m) => m.done === 'closeup' || m.failed === 'closeup');
  await run('python3', [join(HERE, 'assets.py'), 'pick-frame', burst, join(WORK, 'lock-closeup.png')], { stdio: ['ignore', 'inherit', 'inherit'] });
  mark(`closeup (${readdirSync(burst).length} frames)`);

  // The human takes control of it and scrolls the shop.
  const page = await rawPage(CDP, checkout.target);
  await sleep(1500);
  b = await toScreen(page, ...centre((await overlay(page)).button));
  await glide(b.x, b.y, 400);
  await xdo('click', 1);
  await waitFor(async () => (await overlay(page)).state === 'unlocked', { timeout: 5000, what: 'Take control (still)' });
  const card = await toScreen(page, 640, 430);
  await glide(card.x, card.y, 400);
  await xdo('click', 5);
  await sleep(900);
  await grab(join(WORK, 'human-control.png'), SW, SH, 0, 0);
  page.close();
  mark('human-control still');

  checkout.send({ do: 'quit' });
  await checkout.exited;
  cdp.close();
  writeFileSync(join(WORK, 'timeline.json'), JSON.stringify(timeline, null, 1) + '\n');
}

main().then(() => process.exit(0), (e) => { console.error(`demo: ${e.stack || e.message}`); process.exit(1); });
