// Memory of N per-session stdio Playwright MCP servers vs one shared HTTP server, N = 1, 3, 5.
//
// Both setups attach to the same headless Chromium over CDP with the same flags (devtools caps,
// roommates' init script and init page). Each client initializes and calls browser_tabs list, so
// every server has really connected to the browser. Then, after a 2 s settle, it sums the resident
// memory (RSS) of the MCP server processes; Chromium is shared by both setups and not counted.
//
//   (cd tests/browser && npm install) && node bench/browser/mcp-memory.mjs
import { spawn, execFileSync } from 'node:child_process';
import { join } from 'node:path';
import { HERE, findChromium, freePort, launchChromium, mcpClient, sleep, tempEnv, OVERLAY, INIT_PAGE } from '../../tests/browser/helpers.mjs';

const CLI = join(HERE, 'node_modules', '@playwright', 'mcp', 'cli.js');
const SIZES = [1, 3, 5];

function rssKb(pid) {
  const out = execFileSync('ps', ['-o', 'rss=', '-p', String(pid)], { encoding: 'utf8' }).trim();
  return Number(out) || 0;
}

let outputDir; // set to a temp dir below, so the servers' page dumps don't land in the repo
function serverArgs(cdpUrl) {
  return [CLI, '--cdp-endpoint', cdpUrl, '--caps', 'devtools', '--init-script', OVERLAY, '--init-page', INIT_PAGE, '--output-dir', outputDir];
}

// A stdio MCP client: newline-delimited JSON-RPC over the child's stdin/stdout.
function stdioServer(cdpUrl, env) {
  const child = spawn(process.execPath, serverArgs(cdpUrl), { env, stdio: ['pipe', 'pipe', 'ignore'] });
  let buf = '';
  const waiting = new Map();
  child.stdout.on('data', (d) => {
    buf += d;
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i);
      buf = buf.slice(i + 1);
      try {
        const m = JSON.parse(line);
        waiting.get(m.id)?.(m);
      } catch {}
    }
  });
  let id = 0;
  const rpc = (method, params, notification = false) => new Promise((resolve) => {
    const msg = notification ? { jsonrpc: '2.0', method, params } : { jsonrpc: '2.0', id: ++id, method, params };
    if (!notification) waiting.set(msg.id, resolve);
    child.stdin.write(JSON.stringify(msg) + '\n');
    if (notification) resolve();
  });
  return {
    child,
    async ready() {
      await rpc('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'bench', version: '0' } });
      await rpc('notifications/initialized', {}, true);
      const r = await rpc('tools/call', { name: 'browser_tabs', arguments: { action: 'list' } });
      if (r.error || r.result?.isError) throw new Error(JSON.stringify(r).slice(0, 300));
    },
  };
}

async function measureStdio(n, cdpUrl, env) {
  const servers = Array.from({ length: n }, () => stdioServer(cdpUrl, env));
  try {
    for (const s of servers) await s.ready();
    await sleep(2000);
    return servers.reduce((sum, s) => sum + rssKb(s.child.pid), 0);
  } finally {
    for (const s of servers) s.child.kill();
    await sleep(300);
  }
}

async function measureShared(n, cdpUrl, env) {
  const port = await freePort();
  const child = spawn(process.execPath, [...serverArgs(cdpUrl), '--port', String(port), '--host', 'localhost'], { env, stdio: 'ignore' });
  try {
    const url = `http://localhost:${port}/mcp`;
    for (let i = 0; i < 100; i++) {
      if (await fetch(url, { method: 'GET' }).then(() => true, () => false)) break;
      await sleep(100);
    }
    const clients = [];
    for (let i = 0; i < n; i++) {
      const c = await mcpClient(url, `bench-${i}`);
      await c.call('browser_tabs', { action: 'list' });
      clients.push(c);
    }
    await sleep(2000);
    const kb = rssKb(child.pid);
    for (const c of clients) await c.close();
    return kb;
  } finally {
    child.kill();
    await sleep(300);
  }
}

const exe = findChromium();
if (!exe) {
  console.error('no Chromium found: run `npx playwright install chromium` in tests/browser');
  process.exit(1);
}
const chrome = await launchChromium(exe);
const E = tempEnv(chrome.port);
outputDir = join(E.home, 'mcp-output');
try {
  const rows = [];
  for (const n of SIZES) {
    const stdio = await measureStdio(n, chrome.url, E.env);
    const shared = await measureShared(n, chrome.url, E.env);
    rows.push({ n, stdio, shared });
    console.error(`n=${n}: stdio ${Math.round(stdio / 1024)} MB, shared ${Math.round(shared / 1024)} MB`);
  }
  console.log('| Sessions | One stdio server per session (sum of RSS) | One shared HTTP server (RSS) | Saved |');
  console.log('|---:|---:|---:|---:|');
  for (const r of rows) {
    const mb = (kb) => `${Math.round(kb / 1024)} MB`;
    console.log(`| ${r.n} | ${mb(r.stdio)} | ${mb(r.shared)} | ${mb(r.stdio - r.shared)} |`);
  }
} finally {
  await chrome.close();
  E.cleanup();
}
