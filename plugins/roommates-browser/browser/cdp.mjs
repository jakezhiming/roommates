#!/usr/bin/env node
// Small CDP client for browser-lock. Python's stdlib has no WebSocket, Node 22+ has one built in,
// so browser-lock shells out to this for the few browser-level calls it needs. It talks to the
// browser endpoint directly, so it works before (or without) any Playwright MCP connection.
//
//   node cdp.mjs --cdp http://localhost:9222 <command> [options]
//
//   version                                  {browser, product}
//   pages                                    {browser, pages: [{target, window, url, title}]}
//   open --title T [--background]            new window with a marker tab titled T: {browser, target, window}
//   close-window --window W                  close every tab in window W; if it is Chrome's last
//                                            window, blank it instead (closing it would quit Chrome)
//   retitle --target ID --title T [--ms N]   title a tab T for N ms (default 60000), then put the
//                                            page's own title back if nothing changed it meanwhile
//
// Output is one JSON object on stdout. Exit codes: 0 ok, 1 CDP error, 2 usage, 3 Chrome not answering.

const USAGE = 'usage: cdp.mjs --cdp URL (version | pages | open --title T | close-window --window W | retitle --target ID --title T [--ms N])';

function parseArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const k = a.slice(2);
      const next = argv[i + 1];
      if (next === undefined || next.startsWith('--')) out[k] = true;
      else { out[k] = next; i++; }
    } else out._.push(a);
  }
  return out;
}

class Down extends Error {}

async function connect(base) {
  if (typeof WebSocket === 'undefined') throw new Error(`Node ${process.versions.node} has no built-in WebSocket; Node 22 or newer is needed`);
  let version;
  try {
    const r = await fetch(`${base}/json/version`, { signal: AbortSignal.timeout(3000) });
    version = await r.json();
  } catch (e) {
    throw new Down(`Chrome isn't answering on ${base} (${e.cause?.code || e.name})`);
  }
  const wsUrl = version.webSocketDebuggerUrl;
  const ws = new WebSocket(wsUrl);
  await new Promise((ok, fail) => {
    const t = setTimeout(() => fail(new Down(`CDP websocket at ${wsUrl} did not open`)), 5000);
    ws.onopen = () => { clearTimeout(t); ok(); };
    ws.onerror = () => { clearTimeout(t); fail(new Down(`CDP websocket at ${wsUrl} failed`)); };
  });
  let id = 0;
  const waiting = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    const w = waiting.get(m.id);
    if (!w) return;
    waiting.delete(m.id);
    if (m.error) w.fail(new Error(`${w.method}: ${m.error.message}`));
    else w.ok(m.result);
  };
  const send = (method, params = {}, sessionId) => new Promise((ok, fail) => {
    const n = ++id;
    const t = setTimeout(() => { waiting.delete(n); fail(new Error(`${method}: no answer in 8 s`)); }, 8000);
    waiting.set(n, { ok: (v) => { clearTimeout(t); ok(v); }, fail: (e) => { clearTimeout(t); fail(e); }, method });
    ws.send(JSON.stringify({ id: n, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
  const browser = String(wsUrl).replace(/\/$/, '').split('/').pop();
  return { send, close: () => ws.close(), browser, product: version.Browser || '' };
}

async function pages(b) {
  const { targetInfos } = await b.send('Target.getTargets');
  const list = targetInfos.filter((t) => t.type === 'page');
  return Promise.all(list.map(async (t) => {
    const w = await b.send('Browser.getWindowForTarget', { targetId: t.targetId }).catch(() => null);
    return { target: t.targetId, window: w ? w.windowId : null, url: t.url, title: t.title };
  }));
}

async function evaluate(b, targetId, expression) {
  const { sessionId } = await b.send('Target.attachToTarget', { targetId, flatten: true });
  try {
    const r = await b.send('Runtime.evaluate', { expression, returnByValue: true }, sessionId);
    return r.result?.value;
  } finally {
    await b.send('Target.detachFromTarget', { sessionId }).catch(() => {});
  }
}

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

function markerPage(title) {
  return '<!doctype html><meta charset="utf-8"><title>' + esc(title) + '</title>' +
    '<body style="font:15px/1.5 system-ui,sans-serif;margin:3em auto;max-width:36em;color:#444">' +
    '<h1 style="font-size:18px">' + esc(title) + '</h1>' +
    '<p>This window belongs to one Claude Code session. Its tabs are driven by that session through ' +
    'the shared Playwright MCP. <code>browser-lock stop</code> closes it.</p>';
}

async function run(cmd, opts, b) {
  switch (cmd) {
    case 'version':
      return { browser: b.browser, product: b.product };
    case 'pages':
      return { browser: b.browser, pages: await pages(b) };
    case 'open': {
      if (!opts.title || opts.title === true) throw new Usage('open needs --title');
      const url = 'data:text/html;charset=utf-8,' + encodeURIComponent(markerPage(opts.title));
      const params = { url, newWindow: true };
      if (opts.background) params.background = true;
      const { targetId } = await b.send('Target.createTarget', params);
      const { windowId } = await b.send('Browser.getWindowForTarget', { targetId });
      return { browser: b.browser, target: targetId, window: windowId };
    }
    case 'close-window': {
      const win = Number(opts.window);
      if (!Number.isFinite(win)) throw new Usage('close-window needs --window <id>');
      const all = await pages(b);
      const mine = all.filter((p) => p.window === win);
      const windows = new Set(all.map((p) => p.window).filter((w) => w !== null));
      if (!mine.length) return { closed: 0, blanked: false };
      if (windows.size <= 1) {
        // Closing Chrome's last window quits Chrome: keep one blank tab instead.
        await evaluate(b, mine[0].target, "location.href = 'about:blank'").catch(() => {});
        for (const p of mine.slice(1)) await b.send('Target.closeTarget', { targetId: p.target }).catch(() => {});
        return { closed: mine.length - 1, blanked: true };
      }
      for (const p of mine) await b.send('Target.closeTarget', { targetId: p.target }).catch(() => {});
      return { closed: mine.length, blanked: false };
    }
    case 'retitle': {
      if (!opts.target || !opts.title || opts.target === true || opts.title === true) throw new Usage('retitle needs --target and --title');
      const ms = Number(opts.ms || 60000);
      await evaluate(b, opts.target, `(() => { const old = document.title, m = ${JSON.stringify(opts.title)};
        document.title = m; setTimeout(() => { if (document.title === m) document.title = old; }, ${ms}); })()`);
      return { target: opts.target };
    }
    default:
      throw new Usage(`unknown command: ${cmd}`);
  }
}

class Usage extends Error {}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const cmd = opts._[0];
  if (!cmd || opts.help || opts.h) { console.log(USAGE); return cmd ? 0 : 2; }
  const base = String(opts.cdp || 'http://localhost:9222').replace(/\/$/, '');
  let b;
  try {
    b = await connect(base);
    const out = await run(cmd, opts, b);
    process.stdout.write(JSON.stringify(out) + '\n');
    return 0;
  } catch (e) {
    process.stderr.write(`cdp.mjs: ${e.message}\n`);
    return e instanceof Down ? 3 : e instanceof Usage ? 2 : 1;
  } finally {
    b?.close();
  }
}

main().then((code) => process.exit(code));
