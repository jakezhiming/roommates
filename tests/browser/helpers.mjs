// Shared setup for the browser e2e tests and the benchmarks: a headless Chromium with a temp
// profile on a free CDP port, temp HOME/XDG dirs, a fixture server, browser-lock runs, and a raw
// CDP client that plays the human (its input goes through no Playwright wrapper).
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import { createRequire } from 'node:module';
import { homedir, tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

export const HERE = dirname(fileURLToPath(import.meta.url));
export const ROOT = join(HERE, '..', '..');
export const PLUGIN = join(ROOT, 'plugins', 'roommates-browser');
export const OVERLAY = join(PLUGIN, 'browser', 'overlay.js');
export const INIT_PAGE = join(PLUGIN, 'browser', 'init-page.js');
export const LOCK_CLI = join(PLUGIN, 'bin', 'browser-lock');
export const PYTHON = process.env.ROOMMATES_TEST_PYTHON || 'python3';

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// One teardown step with a time limit, so a close that never returns can't hang the suite (and CI)
// for hours. A step that runs over is left behind; a slow one is logged by name either way.
export async function bounded(what, step, ms = 5000) {
  const t0 = Date.now();
  let timer;
  const over = new Promise((r) => { timer = setTimeout(() => r(true), ms); });
  const timedOut = await Promise.race([Promise.resolve().then(step).then(() => false, () => false), over]);
  clearTimeout(timer);
  if (timedOut) console.error(`teardown: ${what} still not done after ${ms} ms, moving on`);
  else if (Date.now() - t0 > 1000) console.error(`teardown: ${what} took ${Date.now() - t0} ms`);
}

// The isolated world init-page.js runs the overlay in (page scripts can't reach it; tests can).
export const WORLD = 'roommates-overlay';

// Evaluate in the overlay's world of a CDP session's top frame. Page.createIsolatedWorld returns
// the world init-page.js made (one per name), or an empty one if the overlay isn't there yet.
async function evaluateInWorld(send, expression) {
  const { frameTree } = await send('Page.getFrameTree');
  const { executionContextId } = await send('Page.createIsolatedWorld', { frameId: frameTree.frame.id, worldName: WORLD });
  const r = await send('Runtime.evaluate', { expression, contextId: executionContextId, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
}

// Playwright's Chromium (never the user's own Chrome or profiles).
export function findChromium() {
  if (process.env.ROOMMATES_TEST_CHROME) return process.env.ROOMMATES_TEST_CHROME;
  // The build `npx playwright install chromium` put there for the pinned playwright-core, if any.
  try {
    const p = createRequire(join(HERE, 'package.json'))('playwright-core').chromium.executablePath();
    if (p && existsSync(p)) return p;
  } catch {}
  const base = process.env.PLAYWRIGHT_BROWSERS_PATH || join(homedir(), '.cache', 'ms-playwright');
  if (!existsSync(base)) return null;
  const dirs = readdirSync(base).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => +b.split('-')[1] - +a.split('-')[1]);
  for (const d of dirs) {
    for (const rel of ['chrome-linux64/chrome', 'chrome-linux/chrome', 'chrome-mac/Chromium.app/Contents/MacOS/Chromium']) {
      const p = join(base, d, rel);
      if (existsSync(p)) return p;
    }
  }
  return null;
}

export async function waitFor(fn, { timeout = 5000, interval = 25, what = 'condition' } = {}) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    last = await fn();
    if (last) return last;
    await sleep(interval);
  }
  throw new Error(`timed out after ${timeout} ms waiting for ${what} (last: ${JSON.stringify(last)})`);
}

export async function launchChromium(exe, extraArgs = []) {
  const dir = mkdtempSync(join(tmpdir(), 'roommates-chrome-'));
  // Its own HOME and XDG dirs too, so Chromium's caches stay out of the real home.
  const env = { ...process.env, HOME: join(dir, 'home'), XDG_CONFIG_HOME: join(dir, 'config'), XDG_CACHE_HOME: join(dir, 'cache'), XDG_DATA_HOME: join(dir, 'data') };
  // No sandbox for this throwaway headless test browser, the way Playwright's own launch() does:
  // Ubuntu 23.10+ restricts unprivileged user namespaces, so Chromium's sandbox can't start there
  // (CI runners included). ROOMMATES_TEST_CHROME_SANDBOX=1 keeps it.
  const sandbox = process.env.ROOMMATES_TEST_CHROME_SANDBOX === '1' ? [] : ['--no-sandbox'];
  const proc = spawn(exe, [
    '--headless=new', '--remote-debugging-port=0', `--user-data-dir=${dir}`, '--no-first-run', '--no-default-browser-check',
    '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows',
    '--window-size=1200,800', ...sandbox, ...extraArgs, 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'], env, detached: true }); // its own process group, so close() can end every helper
  let stderr = '';
  proc.stderr.on('data', (d) => { stderr = (stderr + d).slice(-4000); });
  const exited = new Promise((r) => proc.once('exit', r));
  const portFile = join(dir, 'DevToolsActivePort');
  try {
    await waitFor(() => {
      if (proc.exitCode !== null) throw new Error(`Chromium exited with code ${proc.exitCode}`);
      return existsSync(portFile) && readFileSync(portFile, 'utf8').includes('\n');
    }, { timeout: Number(process.env.ROOMMATES_TEST_CHROME_TIMEOUT_MS) || 30000, what: `Chromium (${exe}) to start` });
  } catch (e) {
    try { process.kill(-proc.pid, 'SIGKILL'); } catch {}
    rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
    throw new Error(`${e.message}\nChromium's stderr:\n${stderr.trim() || '(empty)'}`);
  }
  const port = Number(readFileSync(portFile, 'utf8').split('\n')[0]);
  const url = `http://127.0.0.1:${port}`;
  return {
    port, url, proc, dir,
    async close() {
      if (proc.exitCode === null) {
        // Ask it to quit (it flushes the profile and stops its helpers), then make sure.
        try {
          const { webSocketDebuggerUrl } = await (await fetch(`${url}/json/version`, { signal: AbortSignal.timeout(2000) })).json();
          const ws = new WebSocket(webSocketDebuggerUrl);
          await new Promise((ok, fail) => { ws.onopen = ok; ws.onerror = fail; setTimeout(fail, 2000); });
          ws.send(JSON.stringify({ id: 1, method: 'Browser.close' }));
        } catch {}
        await Promise.race([exited, sleep(5000)]);
        try { process.kill(-proc.pid, 'SIGKILL'); } catch {}
      }
      for (let i = 0; i < 30; i++) {
        try {
          rmSync(dir, { recursive: true, force: true });
          return;
        } catch {
          await sleep(100); // a helper process still writing to the profile
        }
      }
    },
  };
}

// Temp HOME and XDG dirs, plus a config pointing roommates at the test Chromium.
export function tempEnv(cdpPort, extra = {}) {
  const home = mkdtempSync(join(tmpdir(), 'roommates-home-'));
  const env = {
    ...process.env,
    HOME: home,
    XDG_STATE_HOME: join(home, 'state'),
    XDG_CACHE_HOME: join(home, 'cache'),
    XDG_CONFIG_HOME: join(home, 'config'),
    XDG_DATA_HOME: join(home, 'data'),
    CLAUDE_PID: String(process.pid),
    ...extra,
  };
  delete env.CLAUDE_CODE_SESSION_ID;
  delete env.ROOMMATES_DISABLE;
  mkdirSync(join(home, 'config', 'roommates'), { recursive: true });
  // Keep the user's node visible even though HOME moved (nvm lives under the real home).
  writeFileSync(join(home, 'config', 'roommates', 'config.toml'),
    `[browser]\ncdp_host = "127.0.0.1"\ncdp_port = ${cdpPort}\nnode = ${JSON.stringify(process.execPath)}\n`);
  env.ROOMMATES_BROWSER_LEASES = join(home, 'state', 'roommates', 'browser');
  env.ROOMMATES_BROWSER_CDP_URL = `http://127.0.0.1:${cdpPort}`;
  env.ROOMMATES_PYTHON = PYTHON;
  return { env, home, cleanup: () => rmSync(home, { recursive: true, force: true }) };
}

// Run browser-lock as a session; out is stdout followed by stderr.
export function browserLock(env, session, ...args) {
  const r = spawnSync(PYTHON, [LOCK_CLI, ...args], { env: { ...env, CLAUDE_CODE_SESSION_ID: session }, encoding: 'utf8', timeout: 30000 });
  return { code: r.status, out: String(r.stdout || '') + String(r.stderr || '') };
}

export function readLease(env, key) {
  try {
    return JSON.parse(readFileSync(join(env.ROOMMATES_BROWSER_LEASES, `${key}.json`), 'utf8'));
  } catch {
    return null;
  }
}

export async function fixtureServer() {
  const server = http.createServer((req, res) => {
    const name = (req.url || '/').split('?')[0].replace(/^\/+/, '') || 'page.html';
    if (name === 'favicon.ico') { res.statusCode = 204; res.end(); return; }
    const file = join(HERE, 'fixtures', name.replace(/[^a-z0-9._-]/gi, ''));
    if (!existsSync(file)) { res.statusCode = 404; res.end('not found'); return; }
    res.setHeader('content-type', 'text/html; charset=utf-8');
    res.end(readFileSync(file));
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  return {
    url: `http://127.0.0.1:${server.address().port}`,
    // close() alone waits for every open connection, and Chromium keeps (or pre-opens) some.
    close: () => new Promise((r) => { server.close(r); server.closeAllConnections(); }),
  };
}

// A raw CDP client on one page target: the "human". Its input goes through Input.* directly,
// like a real mouse and keyboard would, without any Playwright wrapper around it.
export async function rawPage(cdpUrl, targetId) {
  const version = await (await fetch(`${cdpUrl}/json/version`)).json();
  const ws = new WebSocket(version.webSocketDebuggerUrl);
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
  const send = (method, params = {}, sessionId) => new Promise((ok, fail) => {
    const n = ++id;
    waiting.set(n, { ok, fail });
    ws.send(JSON.stringify({ id: n, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  const s = (method, params) => send(method, params, sessionId);
  const mouse = (type, x, y, extra = {}) => s('Input.dispatchMouseEvent', { type, x, y, button: 'left', ...extra });
  return {
    send: s,
    async click(x, y) {
      await mouse('mouseMoved', x, y, { button: 'none' });
      await mouse('mousePressed', x, y, { clickCount: 1, buttons: 1 });
      await mouse('mouseReleased', x, y, { clickCount: 1 });
    },
    // A real mouse: a stream of moves ~10 ms apart, then a press where it stopped.
    async moveStream(x0, y0, x1, y1, steps = 15, gap = 10) {
      for (let i = 1; i <= steps; i++) {
        await mouse('mouseMoved', x0 + ((x1 - x0) * i) / steps, y0 + ((y1 - y0) * i) / steps, { button: 'none' });
        await sleep(gap);
      }
    },
    async press(x, y) {
      await mouse('mousePressed', x, y, { clickCount: 1, buttons: 1 });
      await mouse('mouseReleased', x, y, { clickCount: 1 });
    },
    async key(text) {
      for (const ch of text) {
        await s('Input.dispatchKeyEvent', { type: 'keyDown', key: ch, text: ch, unmodifiedText: ch });
        await s('Input.dispatchKeyEvent', { type: 'keyUp', key: ch });
      }
    },
    async insertText(text) {
      await s('Input.insertText', { text });
    },
    async wheel(x, y, dy) {
      await s('Input.dispatchMouseEvent', { type: 'mouseWheel', x, y, deltaX: 0, deltaY: dy });
    },
    async evaluate(expression) {
      const r = await s('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
      return r.result.value;
    },
    // In the overlay's world, where window.__roommates lives.
    overlay: (expression) => evaluateInWorld(s, expression),
    close: () => ws.close(),
  };
}

export async function targetIdOf(page) {
  const s = await page.context().newCDPSession(page);
  try {
    return (await s.send('Target.getTargetInfo')).targetInfo.targetId;
  } finally {
    await s.detach().catch(() => {});
  }
}

// The agent's page: the context page whose target is the lease's marker tab.
export async function pageForTarget(context, targetId) {
  return waitFor(async () => {
    for (const p of context.pages()) if ((await targetIdOf(p).catch(() => null)) === targetId) return p;
    return null;
  }, { timeout: 5000, what: `page for target ${targetId}` });
}

export async function freePort() {
  const srv = net.createServer();
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  const { port } = srv.address();
  await new Promise((r) => srv.close(r));
  return port;
}

// Is anything listening on this loopback port? Tries 127.0.0.1 and ::1, since a server bound to
// `localhost` listens on whichever the machine resolves first.
export async function portOpen(port) {
  for (const host of ['127.0.0.1', '::1']) {
    const ok = await new Promise((r) => {
      const s = net.connect(port, host, () => { s.end(); r(true); }).on('error', () => r(false));
    });
    if (ok) return true;
  }
  return false;
}

// A minimal MCP client for the streamable HTTP transport (JSON or SSE answers).
export async function mcpClient(url, name) {
  let session = null;
  let id = 0;
  async function rpc(method, params, notification = false) {
    const body = notification ? { jsonrpc: '2.0', method, params } : { jsonrpc: '2.0', id: ++id, method, params };
    const r = await fetch(url, {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', ...(session ? { 'mcp-session-id': session } : {}) },
      body: JSON.stringify(body),
    });
    session ||= r.headers.get('mcp-session-id');
    const text = await r.text();
    if (notification) return null;
    if (!r.ok) throw new Error(`${method}: HTTP ${r.status} ${text.slice(0, 200)}`);
    const msgs = (r.headers.get('content-type') || '').includes('text/event-stream')
      ? text.split('\n').filter((l) => l.startsWith('data: ')).map((l) => JSON.parse(l.slice(6)))
      : [JSON.parse(text)];
    const msg = msgs.find((m) => m.id === body.id);
    if (!msg) throw new Error(`${method}: no answer in ${text.slice(0, 200)}`);
    if (msg.error) throw new Error(`${method}: ${msg.error.message}`);
    return msg.result;
  }
  await rpc('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name, version: '0' } });
  await rpc('notifications/initialized', {}, true);
  return {
    async call(tool, args = {}) {
      const res = await rpc('tools/call', { name: tool, arguments: args });
      const text = (res.content || []).filter((c) => c.type === 'text').map((c) => c.text).join('\n');
      if (res.isError) throw new Error(`${tool}: ${text.slice(0, 400)}`);
      return { text, content: res.content || [] };
    },
    close: () => fetch(url, { method: 'DELETE', headers: { 'mcp-session-id': session } }).catch(() => {}),
  };
}

// Evaluate in the overlay's world of a Playwright page (a throwaway CDP session per call).
export async function overlayEval(page, expression) {
  const s = await page.context().newCDPSession(page);
  try {
    return await evaluateInWorld((method, params) => s.send(method, params), expression);
  } finally {
    await s.detach().catch(() => {});
  }
}

export const overlayInfo = (page) => overlayEval(page, 'window.__roommates?.info() ?? null');

export async function center(page, selector) {
  const b = await page.locator(selector).boundingBox();
  return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
}
