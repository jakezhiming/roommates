// Integration test: the real pinned @playwright/mcp, started by browser-mcp over HTTP against a
// headless Chromium, driven through a minimal MCP client. Proves the input wrapper covers the
// MCP's own tools (not just the Playwright API), with two sessions sharing one server.
//
//   cd tests/browser && npm install && node --test mcp.test.mjs
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { appendFileSync, existsSync } from 'node:fs';
import net from 'node:net';
import { join } from 'node:path';
import { after, before, describe, it } from 'node:test';
import {
  HERE, PLUGIN, PYTHON, browserLock, findChromium, fixtureServer, launchChromium, rawPage, readLease, sleep, tempEnv, waitFor,
} from './helpers.mjs';

const exe = findChromium();
const MCP_CLI = join(HERE, 'node_modules', '@playwright', 'mcp', 'cli.js');
const skip = !exe ? 'no Chromium found: run `npx playwright install chromium` or set ROOMMATES_TEST_CHROME'
  : !existsSync(MCP_CLI) ? '@playwright/mcp is not installed: run `npm install` in tests/browser' : false;

export async function freePort() {
  const srv = net.createServer();
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  const { port } = srv.address();
  await new Promise((r) => srv.close(r));
  return port;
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

// browser_tabs list, then select the tab whose title is the lease's marker.
async function selectMarker(client, marker) {
  const { text } = await client.call('browser_tabs', { action: 'list' });
  const line = text.split('\n').find((l) => l.includes(marker));
  assert.ok(line, `marker ${marker} not in:\n${text}`);
  const index = Number(line.match(/(\d+)/)[1]);
  await client.call('browser_tabs', { action: 'select', index });
}

describe('the real Playwright MCP over HTTP', { skip }, () => {
  let chrome, fx, E, server, url, a, b, humanA, humanB;
  const A = 'aaaaaaaa-0000-4000-8000-00000000000a';
  const B = 'bbbbbbbb-0000-4000-8000-00000000000b';
  const stateA = (expr) => humanA.evaluate(expr);
  const stateB = (expr) => humanB.evaluate(expr);

  before(async () => {
    chrome = await launchChromium(exe);
    fx = await fixtureServer();
    const mcpPort = await freePort();
    E = tempEnv(chrome.port);
    appendFileSync(join(E.env.XDG_CONFIG_HOME, 'roommates', 'config.toml'), `mcp_port = ${mcpPort}\nmcp_dir = ${JSON.stringify(HERE)}\n`);
    server = spawn(PYTHON, [join(PLUGIN, 'bin', 'browser-mcp'), '--no-install'], { env: E.env, stdio: ['ignore', 'ignore', 'pipe'] });
    server.stderr.on('data', () => {}); // pw:api logging; drained so the pipe never fills
    await waitFor(() => new Promise((r) => {
      const s = net.connect(mcpPort, '127.0.0.1', () => { s.end(); r(true); }).on('error', () => r(false));
    }), { timeout: 20000, what: 'the MCP server to listen' });
    url = `http://localhost:${mcpPort}/mcp`;

    assert.equal(browserLock(E.env, A, 'lock', '--title', 'demo: checkout flow').code, 0);
    assert.equal(browserLock(E.env, B, 'lock', '--title', 'demo: settings page').code, 0);
    a = await mcpClient(url, 'session-a');
    b = await mcpClient(url, 'session-b');
    await selectMarker(a, 'roommates: demo: checkout flow [aaaaaaaa]');
    await selectMarker(b, 'roommates: demo: settings page [bbbbbbbb]');
    await a.call('browser_navigate', { url: `${fx.url}/page.html` });
    await b.call('browser_navigate', { url: `${fx.url}/page.html` });
    humanA = await rawPage(chrome.url, readLease(E.env, 'aaaaaaaa').target);
    humanB = await rawPage(chrome.url, readLease(E.env, 'bbbbbbbb').target);
    await waitFor(async () => (await stateA('window.__roommates?.info().shield')) === true, { what: 'A locked' });
    await waitFor(async () => (await stateB('window.__roommates?.info().shield')) === true, { what: 'B locked' });
  });

  after(async () => {
    humanA?.close();
    humanB?.close();
    await a?.close();
    await b?.close();
    if (server && server.exitCode === null) {
      server.kill('SIGTERM');
      await Promise.race([new Promise((r) => server.once('exit', r)), sleep(3000)]);
    }
    await fx?.close();
    await chrome?.close();
    E?.cleanup();
  });

  it('lands every MCP input tool on a locked page', async () => {
    await a.call('browser_click', { target: '#btn', element: 'Press me' });
    assert.equal(await stateA("document.querySelector('#clicks').textContent"), '1');
    await a.call('browser_click', { target: '#btn', element: 'Press me', doubleClick: true });
    assert.equal(await stateA("document.querySelector('#clicks').textContent"), '3');
    await a.call('browser_type', { target: '#field', element: 'Name', text: 'Ada' });
    await a.call('browser_type', { target: '#field', element: 'Name', text: ' L', slowly: true });
    await a.call('browser_press_key', { key: 'End' });
    await a.call('browser_press_key', { key: '!' });
    assert.equal(await stateA("document.querySelector('#field').value"), 'Ada L!');
    await a.call('browser_fill_form', {
      fields: [
        { name: 'Notes', type: 'textbox', target: '#notes', value: 'from the form tool' },
        { name: 'Agree', type: 'checkbox', target: '#agree', value: 'true' },
        { name: 'Size', type: 'combobox', target: '#size', value: 'Medium' },
      ],
    });
    assert.equal(await stateA("[document.querySelector('#notes').value, document.querySelector('#agree').checked, document.querySelector('#size').value].join('|')"), 'from the form tool|true|m');
    await a.call('browser_select_option', { target: '#size', element: 'Size', values: ['l'] });
    assert.equal(await stateA("document.querySelector('#size').value"), 'l');
    await a.call('browser_hover', { target: '#menu', element: 'Menu' });
    assert.equal(await stateA('window.seen.mouseenter'), 1);
    await a.call('browser_drag', { startTarget: '#drag', startElement: 'drag me', endTarget: '#drop', endElement: 'drop here' });
    assert.equal(await stateA("document.querySelector('#drop').textContent"), 'dropped');
    await a.call('browser_run_code_unsafe', { code: "async (page) => { await page.locator('#btn').click(); await page.keyboard.press('Tab'); await page.mouse.wheel(0, 50); }" });
    assert.equal(await stateA("document.querySelector('#clicks').textContent"), '4');
  });

  it('keeps the human out of the same page meanwhile', async () => {
    await waitFor(async () => (await stateA('window.__roommates.info().shield')) === true, { what: 'the shield back' });
    const before = await stateA('JSON.stringify(window.seen)');
    const r = await stateA("(() => { const b = document.querySelector('#btn').getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()");
    await humanA.click(r[0], r[1]);
    await humanA.key('zz');
    await sleep(150);
    assert.equal(await stateA('JSON.stringify(window.seen)'), before);
  });

  it('keeps the overlay out of snapshots and screenshots', async () => {
    const snap = await a.call('browser_snapshot');
    assert.doesNotMatch(snap.text, /Take control|Claude is driving|demo: checkout flow/);
    const shot = await a.call('browser_take_screenshot', { type: 'png' });
    assert.ok(shot.content.some((c) => c.type === 'image'), 'an image came back');
    assert.equal(await stateA('window.__roommates.info().hide'), false, 'shown again after the screenshot');
  });

  it('keeps each session in its own window', async () => {
    await b.call('browser_click', { target: '#btn', element: 'Press me' });
    assert.equal(await stateB("document.querySelector('#clicks').textContent"), '1');
    assert.equal(await stateA("document.querySelector('#clicks').textContent"), '4');
    assert.equal(await stateB('window.__roommates.info().title'), 'demo: settings page');
  });

  it('flips the lease from the pill once, though two connections see the click', async () => {
    const info = await stateA('window.__roommates.info()');
    await humanA.click(info.button.x + info.button.width / 2, info.button.y + info.button.height / 2);
    await waitFor(() => readLease(E.env, 'aaaaaaaa')?.state === 'unlocked', { what: 'A unlocked by the pill' });
    assert.equal(readLease(E.env, 'aaaaaaaa').state_by, 'human');
    assert.equal(readLease(E.env, 'bbbbbbbb').state, 'locked', 'B is untouched');
    const r = await stateA("(() => { const b = document.querySelector('#btn').getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()");
    await humanA.click(r[0], r[1]);
    await waitFor(async () => (await stateA("document.querySelector('#clicks').textContent")) === '5', { what: 'the human\'s click' });
  });

  it('frees the window when the session stops', async () => {
    assert.equal(browserLock(E.env, B, 'stop').code, 0);
    await waitFor(async () => {
      const list = await (await fetch(`${chrome.url}/json/list`)).json();
      return !list.some((t) => t.title.includes('[bbbbbbbb]') || t.id === readLease(E.env, 'bbbbbbbb')?.target);
    }, { what: 'B\'s window to close' });
  });
});
