'use strict';
// roommates-browser init page. The shared Playwright MCP loads it with --init-page and calls
// `default({ page })` once for every page each client connection sees. It runs in the MCP's Node
// process and does four things:
//
// 1. Tells each page's overlay (overlay.js) its window's lease state. Page -> window comes from
//    CDP Browser.getWindowForTarget; window -> lease from the lease files browser-lock writes.
//    It polls the lease directory (every POLL_MS) and pushes changes, plus a heartbeat so a page
//    whose MCP went away stops blocking input.
// 2. Carries the pill's buttons back: the overlay calls the __roommatesBrowser binding, and this
//    runs `browser-lock pill-state KEY STATE`, so the lease file has one writer and one lock.
// 3. Wraps Playwright's input methods (Locator, Page, Frame, ElementHandle, Mouse, Keyboard,
//    Touchscreen) so the page's shield lets the agent's input through for exactly the length of
//    each call, and hides the overlay while a screenshot is taken.
// 4. Sets short default timeouts (actions 8 s, navigation 30 s) so code run through
//    browser_run_code_unsafe fails fast on a bad selector instead of hanging for 30 s.
//
// Nothing here may throw into the MCP: a failure leaves the page exactly as plain Playwright
// would (no overlay state = nothing drawn, nothing blocked).

const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { execFile } = require('child_process');

const BINDING = '__roommatesBrowser';
const POLL_MS = 250;
const HEARTBEAT_MS = 2000;
const WINDOW_TTL_MS = 2000;
const HOLD_MS = 3000; // a pass or hide lasts this long unless renewed (every HOLD_MS / 3)
const EVAL_TIMEOUT_MS = 1000;

const env = process.env;
const stateHome = () => (env.XDG_STATE_HOME && path.isAbsolute(env.XDG_STATE_HOME) ? env.XDG_STATE_HOME : path.join(os.homedir(), '.local', 'state'));
const LEASE_DIR = env.ROOMMATES_BROWSER_LEASES || path.join(stateHome(), 'roommates', 'browser');
const PILL_FILE = env.ROOMMATES_BROWSER_PILL_FILE || path.join(stateHome(), 'roommates', 'browser-pill.json');
const CDP_URL = (env.ROOMMATES_BROWSER_CDP_URL || '').replace(/\/$/, '');
const LOCK_CLI = env.ROOMMATES_BROWSER_LOCK_CLI || path.join(__dirname, '..', 'bin', 'browser-lock');
const PYTHON = env.ROOMMATES_PYTHON || 'python3';
const CURSOR = env.ROOMMATES_BROWSER_CURSOR !== '0';
const ACTION_TIMEOUT = Number(env.ROOMMATES_BROWSER_ACTION_TIMEOUT_MS) || 8000;
const NAV_TIMEOUT = Number(env.ROOMMATES_BROWSER_NAVIGATION_TIMEOUT_MS) || 30000;
const OVERLAY_PATH = path.join(__dirname, 'overlay.js');

const debug = env.ROOMMATES_BROWSER_DEBUG ? (...a) => process.stderr.write(`roommates-browser: ${a.join(' ')}\n`) : () => {};

// ---------------------------------------------------------------------------------------------
// Leases (read-only here; browser-lock writes them)
// ---------------------------------------------------------------------------------------------

const leaseCache = new Map(); // key -> {sig, data}
let liveLeases = [];
let leaseVersion = 0;

function procStart(pid) {
  if (process.platform !== 'linux') return undefined;
  try {
    const stat = fs.readFileSync(`/proc/${pid}/stat`, 'utf8');
    return stat.slice(stat.lastIndexOf(')') + 2).split(' ')[19];
  } catch {
    return null;
  }
}

function ownerAlive(d) {
  const pid = Number(d.pid || 0);
  if (!pid) return true; // made outside Claude Code: live until released
  try {
    process.kill(pid, 0);
  } catch (e) {
    if (e.code !== 'EPERM') return false;
  }
  const start = procStart(pid);
  return start === undefined || !d.pid_start || start === d.pid_start;
}

function pollLeases() {
  let names = [];
  try {
    names = fs.readdirSync(LEASE_DIR);
  } catch {}
  const seen = new Set();
  let changed = false;
  for (const f of names) {
    if (!f.endsWith('.json') || f.startsWith('.')) continue;
    const key = f.slice(0, -5);
    seen.add(key);
    let sig;
    try {
      const s = fs.statSync(path.join(LEASE_DIR, f));
      sig = `${s.mtimeMs}:${s.size}`;
    } catch {
      continue;
    }
    if (leaseCache.get(key)?.sig === sig) continue;
    try {
      const data = JSON.parse(fs.readFileSync(path.join(LEASE_DIR, f), 'utf8'));
      leaseCache.set(key, { sig, data });
      changed = true;
    } catch {}
  }
  for (const key of [...leaseCache.keys()]) {
    if (!seen.has(key)) {
      leaseCache.delete(key);
      changed = true;
    }
  }
  const live = [...leaseCache.values()].map((v) => v.data).filter((d) => d && d.window_id != null && ownerAlive(d));
  const ids = live.map((d) => `${d.key}:${d.state}:${d.updated}`).join('|');
  if (changed || ids !== liveLeases.ids) {
    liveLeases = live;
    liveLeases.ids = ids;
    leaseVersion++;
  }
}

let pillPositions = {};
let pillSig = '';
function readPill() {
  try {
    const s = fs.statSync(PILL_FILE);
    const sig = `${s.mtimeMs}:${s.size}`;
    if (sig !== pillSig) {
      pillPositions = JSON.parse(fs.readFileSync(PILL_FILE, 'utf8')) || {};
      pillSig = sig;
    }
  } catch {}
}

function savePill(origin, fx, fy) {
  if (typeof origin !== 'string' || !origin || origin === 'null') return;
  readPill();
  pillPositions[origin] = { fx: Math.min(1, Math.max(0, +fx || 0)), fy: Math.min(1, Math.max(0, +fy || 0)) };
  const tmp = `${PILL_FILE}.${process.pid}.tmp`;
  try {
    fs.mkdirSync(path.dirname(PILL_FILE), { recursive: true });
    fs.writeFileSync(tmp, JSON.stringify(pillPositions));
    fs.renameSync(tmp, PILL_FILE);
  } catch (e) {
    debug('pill position not saved:', e.message);
  }
}

// The running Chrome's id (from /json/version), so a lease from before a Chrome restart can't
// match a new window that happens to get the same id.
let browserId = null;
let browserIdAt = 0;
async function refreshBrowserId() {
  if (!CDP_URL || Date.now() - browserIdAt < 10000) return;
  browserIdAt = Date.now();
  try {
    const r = await fetch(`${CDP_URL}/json/version`, { signal: AbortSignal.timeout(2000) });
    const ws = String((await r.json()).webSocketDebuggerUrl || '');
    browserId = ws.replace(/\/$/, '').split('/').pop() || null;
  } catch {}
}

function leaseFor(ps) {
  if (ps.windowId == null) return null;
  for (const d of liveLeases) {
    if (d.window_id !== ps.windowId) continue;
    if (browserId && d.browser && d.browser !== browserId) continue;
    return d;
  }
  return null;
}

// ---------------------------------------------------------------------------------------------
// Pages
// ---------------------------------------------------------------------------------------------

const pages = new Map(); // Page -> PageState
let overlaySource = null;
let wrapped = false;

// Resolve with p's value, or undefined after ms (a busy or paused page must not stall the MCP).
function withTimeout(p, ms) {
  let timer;
  const t = new Promise((resolve) => {
    timer = setTimeout(resolve, ms);
  });
  return Promise.race([p, t]).finally(() => clearTimeout(timer));
}

class PageState {
  constructor(page) {
    this.page = page;
    this.holder = crypto.randomBytes(4).toString('hex');
    this.session = null;
    this.windowId = null;
    this.windowAt = 0;
    this.pushed = '';
    this.pushedAt = 0;
    this.lease = null;
    this.state = 'off';
    this.inflight = false;
    this.depth = { pass: 0, hide: 0 };
    this.renew = { pass: null, hide: null };
    this.sent = { pass: false, hide: false };
    this.closed = false;
    this.ready = this.setup().catch((e) => debug('setup failed:', e.message));
  }

  async setup() {
    const s = await this.page.context().newCDPSession(this.page);
    if (this.closed) return s.detach().catch(() => {});
    this.session = s;
    s.on('Runtime.bindingCalled', (e) => {
      if (e.name === BINDING) this.onBinding(e.payload);
    });
    // Runtime.enable keeps the binding across navigations (without it, it's gone after the first).
    await s.send('Runtime.enable');
    await s.send('Runtime.addBinding', { name: BINDING });
    await this.refreshWindow(true);
    await this.push(true);
  }

  forget() {
    if (this.closed) return;
    this.closed = true;
    for (const k of ['pass', 'hide']) clearInterval(this.renew[k]);
    pages.delete(this.page);
    this.session?.detach().catch(() => {});
  }

  async refreshWindow(force) {
    if (!this.session || (!force && Date.now() - this.windowAt < WINDOW_TTL_MS)) return;
    this.windowAt = Date.now();
    try {
      const r = await withTimeout(this.session.send('Browser.getWindowForTarget'), EVAL_TIMEOUT_MS);
      if (r) this.windowId = r.windowId;
    } catch {
      this.windowId = null;
    }
  }

  payload() {
    const d = leaseFor(this);
    this.lease = d;
    this.state = d ? (d.state === 'unlocked' ? 'unlocked' : 'locked') : 'off';
    if (!d) return { state: 'off' };
    let origin = '';
    try {
      origin = new URL(this.page.url()).origin;
    } catch {}
    return {
      state: this.state,
      title: d.title || d.key || '',
      say: this.state === 'locked' ? d.say || '' : '',
      wrapped,
      cursor: CURSOR,
      pos: pillPositions[origin] || null,
    };
  }

  async evaluate(expression) {
    if (!this.session) return undefined;
    const r = await withTimeout(this.session.send('Runtime.evaluate', { expression, returnByValue: true }), EVAL_TIMEOUT_MS);
    return r?.result?.value;
  }

  // Send the state to the page if it changed, or as a heartbeat. Injects the overlay into a
  // document that was loaded before this MCP connection attached (no init script ran there).
  async push(force = false) {
    if (this.closed || !this.session || this.inflight) return;
    const p = this.payload();
    const json = JSON.stringify(p);
    const due = p.state !== 'off' && Date.now() - this.pushedAt >= HEARTBEAT_MS;
    if (!force && !due && json === this.pushed) return;
    this.inflight = true;
    try {
      const msg = JSON.stringify({ ...p, holder: this.holder, pass: this.depth.pass > 0 ? HOLD_MS : 0 });
      const call = `(() => { const r = window.__roommates; return r ? r.set(${msg}) : 'missing'; })()`;
      let res = await this.evaluate(call);
      if (res === 'missing' && p.state !== 'off') {
        if (overlaySource === null) overlaySource = fs.readFileSync(OVERLAY_PATH, 'utf8');
        await this.evaluate(overlaySource);
        res = await this.evaluate(call);
      }
      if (res !== undefined) {
        this.pushed = json;
        this.pushedAt = Date.now();
      }
    } catch (e) {
      debug('push failed:', e.message);
    } finally {
      this.inflight = false;
    }
  }

  onBinding(payload) {
    let msg;
    try {
      msg = JSON.parse(payload);
    } catch {
      return;
    }
    if (msg.op === 'hello') {
      this.pushed = '';
      this.push(true);
    } else if (msg.op === 'set' && (msg.state === 'locked' || msg.state === 'unlocked')) {
      setLeaseState(this.lease || leaseFor(this), msg.state);
    } else if (msg.op === 'pos') {
      savePill(msg.origin, msg.fx, msg.fy);
    }
  }

  // Lift the shield (pass) or hide the overlay (hide) for one Playwright call. Reference counted
  // so nested calls (Locator.click -> Frame.click) cost one round trip; renewed while the call
  // runs; expires by itself in HOLD_MS if this process dies mid-call.
  async acquire(kind) {
    // Only a locked page has a shield to lift; anything drawn (locked or unlocked) hides for
    // screenshots. Other pages skip the round trip.
    const needed = () => (kind === 'pass' ? this.state === 'locked' : this.state !== 'off');
    this.depth[kind]++;
    if (this.depth[kind] === 1) {
      await withTimeout(this.ready, EVAL_TIMEOUT_MS);
      const expr = `window.__roommates && window.__roommates.hold(${JSON.stringify(this.holder)}, ${JSON.stringify(kind)}, ${HOLD_MS})`;
      this.sent[kind] = needed();
      if (this.sent[kind]) await this.evaluate(expr).catch(() => {});
      this.renew[kind] = setInterval(() => {
        if (needed()) {
          this.sent[kind] = true;
          this.evaluate(expr).catch(() => {});
        }
      }, HOLD_MS / 3);
      this.renew[kind].unref?.();
    }
    let released = false;
    return () => {
      if (released) return;
      released = true;
      if (--this.depth[kind] > 0) return;
      clearInterval(this.renew[kind]);
      if (this.sent[kind]) {
        this.sent[kind] = false;
        this.evaluate(`window.__roommates && window.__roommates.hold(${JSON.stringify(this.holder)}, ${JSON.stringify(kind)}, 0)`).catch(() => {});
      }
    };
  }
}

const recent = new Map(); // dedupe pill clicks seen by several MCP connections
function setLeaseState(lease, state) {
  if (!lease || !lease.key) return;
  const id = `${lease.key}:${state}`;
  if (Date.now() - (recent.get(id) || 0) < 1500) return;
  recent.set(id, Date.now());
  execFile(PYTHON, [LOCK_CLI, 'pill-state', lease.key, state], { timeout: 10000 }, (err, _out, stderr) => {
    if (err) debug('pill-state failed:', stderr || err.message);
    pollLeases();
    for (const ps of pages.values()) ps.push();
  });
}

// One loop for every page of every connection in this process.
let loop = null;
function startLoop() {
  if (loop) return;
  loop = setInterval(() => {
    pollLeases();
    readPill();
    refreshBrowserId();
    for (const ps of pages.values()) {
      ps.refreshWindow(false).then(() => ps.push(), () => {});
    }
  }, POLL_MS);
  loop.unref?.();
}

// ---------------------------------------------------------------------------------------------
// Input wrappers
// ---------------------------------------------------------------------------------------------

const INPUT = {
  page: ['click', 'dblclick', 'tap', 'fill', 'type', 'press', 'check', 'uncheck', 'setChecked', 'selectOption', 'hover', 'dragAndDrop', 'setInputFiles'],
  frame: ['click', 'dblclick', 'tap', 'fill', 'type', 'press', 'check', 'uncheck', 'setChecked', 'selectOption', 'hover', 'dragAndDrop', 'setInputFiles'],
  locator: ['click', 'dblclick', 'tap', 'fill', 'clear', 'type', 'press', 'pressSequentially', 'check', 'uncheck', 'setChecked', 'selectOption', 'hover', 'dragTo', 'setInputFiles'],
  handle: ['click', 'dblclick', 'tap', 'fill', 'type', 'press', 'check', 'uncheck', 'setChecked', 'selectOption', 'hover', 'setInputFiles'],
  keyboard: ['down', 'up', 'press', 'type', 'insertText'],
  mouse: ['move', 'down', 'up', 'click', 'dblclick', 'wheel'],
  touchscreen: ['tap'],
};
const SCREENSHOT = { page: ['screenshot'], locator: ['screenshot'], handle: ['screenshot'] };

const pageOf = {
  page: (o) => o,
  frame: (o) => o.page(),
  locator: (o) => o.page(),
  handle: (o) => (o._frame && typeof o._frame.page === 'function' ? o._frame.page() : null),
  keyboard: (o) => o._page,
  mouse: (o) => o._page,
  touchscreen: (o) => o._page,
};

const WRAPPED = Symbol.for('roommates.wrapped');
let wrappedCount = 0;

function wrap(proto, kind, names, holdKind) {
  if (!proto) return;
  for (const name of names) {
    const orig = proto[name];
    if (typeof orig !== 'function' || orig[WRAPPED]) continue;
    const fn = async function (...args) {
      let page = null;
      try {
        page = pageOf[kind](this);
      } catch {}
      const ps = page && pages.get(page);
      const release = ps ? await ps.acquire(holdKind).catch(() => null) : null;
      try {
        return await orig.apply(this, args);
      } finally {
        if (release) release();
      }
    };
    fn[WRAPPED] = true;
    Object.defineProperty(fn, 'name', { value: name });
    proto[name] = fn;
    wrappedCount++;
  }
}

function installWrappers(page) {
  if (wrapped) return;
  const protos = {
    page: Object.getPrototypeOf(page),
    frame: Object.getPrototypeOf(page.mainFrame()),
    locator: Object.getPrototypeOf(page.locator('html')),
    keyboard: Object.getPrototypeOf(page.keyboard),
    mouse: Object.getPrototypeOf(page.mouse),
    touchscreen: Object.getPrototypeOf(page.touchscreen),
  };
  for (const [kind, proto] of Object.entries(protos)) {
    wrap(proto, kind, INPUT[kind], 'pass');
    if (SCREENSHOT[kind]) wrap(proto, kind, SCREENSHOT[kind], 'hide');
  }
  wrapped = true;
  debug(`wrapped ${wrappedCount} input methods`);
}

// ElementHandle has no instance to hand until a page evaluates something: get one once.
let handleWrapped = false;
async function wrapElementHandle(page) {
  if (handleWrapped) return;
  handleWrapped = true;
  try {
    const h = await page.mainFrame().evaluateHandle('document.documentElement');
    const el = h.asElement();
    if (el) {
      const proto = Object.getPrototypeOf(el);
      wrap(proto, 'handle', INPUT.handle, 'pass');
      wrap(proto, 'handle', SCREENSHOT.handle, 'hide');
    }
    await h.dispose().catch(() => {});
  } catch (e) {
    handleWrapped = false;
    debug('ElementHandle not wrapped yet:', e.message);
  }
}

// ---------------------------------------------------------------------------------------------
// Entry point
// ---------------------------------------------------------------------------------------------

const contexts = new WeakSet();
const browsers = new WeakSet();

async function initPage({ page }) {
  try {
    const context = page.context();
    if (!contexts.has(context)) {
      contexts.add(context);
      context.setDefaultTimeout(ACTION_TIMEOUT);
      context.setDefaultNavigationTimeout(NAV_TIMEOUT);
    }
    installWrappers(page);
    if (pages.has(page)) return;
    pollLeases();
    readPill();
    refreshBrowserId();
    const ps = new PageState(page);
    pages.set(page, ps);
    page.once('close', () => ps.forget());
    // One listener per connection, not per page: forget every page it had when it drops.
    const browser = context.browser();
    if (browser && !browsers.has(browser)) {
      browsers.add(browser);
      browser.once('disconnected', () => {
        for (const other of [...pages.values()]) if (other.page.context().browser() === browser) other.forget();
      });
    }
    startLoop();
    // Don't hold up the MCP's tab setup on a busy page: the rest happens in the background.
    wrapElementHandle(page);
  } catch (e) {
    debug('init failed:', e.message);
  }
}

module.exports = { default: initPage, _test: { pages, pollLeases, leaseFor, INPUT, get wrapped() { return wrapped; }, get wrappedCount() { return wrappedCount; } } };
