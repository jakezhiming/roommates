'use strict';
// roommates-browser init page. The shared Playwright MCP loads it with --init-page and calls
// `default({ page })` once for every page each client connection sees. It runs in the MCP's Node
// process and does five things:
//
// 0. Puts the overlay (overlay.js) into every document of the page, in an isolated world of its
//    own (CDP Page.addScriptToEvaluateOnNewDocument with a worldName). The page's own scripts
//    share the DOM with it but none of its JavaScript: they can't see or call the overlay's API
//    or the binding, so they can't read the session's title, unlock themselves or press the pill.
// 1. Tells each page's overlay its window's lease state. Page -> window comes from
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
const WORLD = 'roommates-overlay'; // the isolated world the overlay and the binding live in
const MAX_BINDING_PAYLOAD = 1000;
const PILL_MAX = 200; // origins remembered; the least recently moved are dropped
const PILL_WRITE_MS = 500;
const PILL_FILE_MAX_BYTES = 1 << 20; // a bigger file (written by an older version) is ignored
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

// Pill positions per origin, {origin: {fx, fy}}, in insertion order: the last moved is last.
let pillPositions = {};
let pillSig = '';
let pillTimer = null;
const ORIGIN_RE = /^https?:\/\/[^\s/]{1,253}$/;
const fraction = (v) => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= 1;

function trimPill(table) {
  const out = {};
  for (const [origin, p] of Object.entries(table && typeof table === 'object' ? table : {})) {
    if (ORIGIN_RE.test(origin) && p && fraction(p.fx) && fraction(p.fy)) out[origin] = { fx: p.fx, fy: p.fy };
  }
  const keys = Object.keys(out);
  for (const k of keys.slice(0, Math.max(0, keys.length - PILL_MAX))) delete out[k];
  return out;
}

function readPill() {
  if (pillTimer) return; // our own change is waiting to be written: don't read over it
  try {
    const s = fs.statSync(PILL_FILE);
    const sig = `${s.mtimeMs}:${s.size}`;
    if (sig !== pillSig) {
      pillSig = sig;
      pillPositions = s.size > PILL_FILE_MAX_BYTES ? {} : trimPill(JSON.parse(fs.readFileSync(PILL_FILE, 'utf8')));
    }
  } catch {}
}

async function writePill() {
  pillTimer = null;
  const tmp = `${PILL_FILE}.${process.pid}.tmp`;
  try {
    await fs.promises.mkdir(path.dirname(PILL_FILE), { recursive: true });
    await fs.promises.writeFile(tmp, JSON.stringify(pillPositions));
    await fs.promises.rename(tmp, PILL_FILE);
  } catch (e) {
    debug('pill position not saved:', e.message);
  }
}

// Remember where the human dragged the pill on this origin. The origin comes from the page's URL
// in this process, never from the message; the table is capped and written at most every
// PILL_WRITE_MS, off the event loop, so no page can grow the file or stall the shared server.
function savePill(origin, fx, fy) {
  if (typeof origin !== 'string' || !ORIGIN_RE.test(origin) || !fraction(fx) || !fraction(fy)) return false;
  readPill();
  delete pillPositions[origin];
  pillPositions[origin] = { fx, fy };
  pillPositions = trimPill(pillPositions);
  if (!pillTimer) pillTimer = setTimeout(writePill, PILL_WRITE_MS);
  return true;
}

function originOf(page) {
  try {
    return new URL(page.url()).origin;
  } catch {
    return '';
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
    this.frameId = null;
    this.contextId = null; // the overlay world's context in the current document
    this.ready = this.setup().catch((e) => debug('setup failed:', e.message));
    this.ready.then(() => this.refreshWindow(true)).then(() => this.push(true), () => {});
  }

  // Attach, and register the overlay and the binding in the overlay's world. initPage waits for
  // this, so the overlay is in place before the agent's first navigation in a new tab.
  async setup() {
    const s = await this.page.context().newCDPSession(this.page);
    if (this.closed) return s.detach().catch(() => {});
    this.session = s;
    s.on('Runtime.bindingCalled', (e) => {
      if (e.name === BINDING) this.onBinding(e.payload);
    });
    s.on('Runtime.executionContextCreated', ({ context: c }) => {
      if (c.name === WORLD && c.auxData && c.auxData.frameId === this.frameId) this.contextId = c.id;
    });
    s.on('Runtime.executionContextDestroyed', (e) => {
      if (e.executionContextId === this.contextId) this.contextId = null;
    });
    s.on('Runtime.executionContextsCleared', () => {
      this.contextId = null;
    });
    // Runtime.enable keeps the binding across navigations (without it, it's gone after the first).
    await s.send('Runtime.enable');
    // Scripts added with Page.addScriptToEvaluateOnNewDocument run at document start only while
    // the Page domain is enabled on this session.
    await s.send('Page.enable');
    this.frameId = (await s.send('Page.getFrameTree')).frameTree.frame.id;
    await s.send('Runtime.addBinding', { name: BINDING, executionContextName: WORLD });
    if (overlaySource === null) overlaySource = fs.readFileSync(OVERLAY_PATH, 'utf8');
    await s.send('Page.addScriptToEvaluateOnNewDocument', { source: overlaySource, worldName: WORLD, runImmediately: true });
  }

  // The overlay world's context in the top frame's current document (made if it's not there yet;
  // every connection's session gets the same world for the same name).
  async world() {
    if (this.contextId == null && this.session && this.frameId) {
      const r = await withTimeout(this.session.send('Page.createIsolatedWorld', { frameId: this.frameId, worldName: WORLD }), EVAL_TIMEOUT_MS);
      if (r) this.contextId = r.executionContextId;
    }
    return this.contextId;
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
    const origin = originOf(this.page);
    return {
      state: this.state,
      title: d.title || d.key || '',
      say: this.state === 'locked' ? d.say || '' : '',
      wrapped,
      cursor: CURSOR,
      pos: pillPositions[origin] || null,
    };
  }

  // Run an expression in the overlay's world (never the page's).
  async evaluate(expression) {
    if (!this.session) return undefined;
    const contextId = await this.world().catch(() => null);
    if (contextId == null) return undefined;
    try {
      const r = await withTimeout(this.session.send('Runtime.evaluate', { expression, contextId, returnByValue: true }), EVAL_TIMEOUT_MS);
      return r?.result?.value;
    } catch (e) {
      if (this.contextId === contextId) this.contextId = null; // navigated away: find it again next time
      throw e;
    }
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

  // Messages from the overlay's pill. Only the overlay's world has the binding, but check the
  // message anyway: it's small, and its fields are what they should be.
  onBinding(payload) {
    if (typeof payload !== 'string' || payload.length > MAX_BINDING_PAYLOAD) return;
    let msg;
    try {
      msg = JSON.parse(payload);
    } catch {
      return;
    }
    if (!msg || typeof msg !== 'object') return;
    if (msg.op === 'hello') {
      this.pushed = '';
      this.push(true);
    } else if (msg.op === 'set' && (msg.state === 'locked' || msg.state === 'unlocked')) {
      setLeaseState(this.lease || leaseFor(this), msg.state);
    } else if (msg.op === 'pos') {
      savePill(originOf(this.page), msg.fx, msg.fy);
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
    if (pages.has(page)) return void (await withTimeout(pages.get(page).ready, 2 * EVAL_TIMEOUT_MS)); // like the MCP: wait for it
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
    // But do wait (briefly) for the overlay to be registered: the MCP navigates a tab only after
    // this returns, so the overlay's listeners go in before the page's own.
    await withTimeout(ps.ready, 2 * EVAL_TIMEOUT_MS);
  } catch (e) {
    debug('init failed:', e.message);
  }
}

module.exports = {
  default: initPage,
  _test: {
    pages, pollLeases, leaseFor, INPUT, PageState, savePill, readPill, WORLD, PILL_MAX,
    get pillPositions() { return pillPositions; },
    get wrapped() { return wrapped; },
    get wrappedCount() { return wrappedCount; },
  },
};
