// Unit tests for init-page.js's pill-position table and its binding checks, without a browser.
// A page used to be able to send `{op: 'pos', origin: <anything>}` in a loop and grow the
// shared server's pill file without limit, rewriting it synchronously on every message.
//
//   cd tests/browser && node --test init-page.test.mjs
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, describe, it } from 'node:test';
import { INIT_PAGE, sleep, waitFor } from './helpers.mjs';

const require = createRequire(import.meta.url);

describe('the init page\'s pill table', () => {
  let dir, file, t, PageState;
  const table = () => JSON.parse(readFileSync(file, 'utf8'));

  before(() => {
    dir = mkdtempSync(join(tmpdir(), 'roommates-pill-'));
    file = join(dir, 'browser-pill.json');
    // init-page.js reads its settings from the environment when it loads.
    process.env.ROOMMATES_BROWSER_PILL_FILE = file;
    process.env.ROOMMATES_BROWSER_LEASES = join(dir, 'leases');
    t = require(INIT_PAGE)._test;
    PageState = t.PageState;
  });
  after(() => {
    delete process.env.ROOMMATES_BROWSER_PILL_FILE;
    delete process.env.ROOMMATES_BROWSER_LEASES;
    rmSync(dir, { recursive: true, force: true });
  });

  // onBinding as the pill's messages reach it, for a page at `url` (no CDP session needed).
  const fakePage = (url) => ({ page: { url: () => url }, lease: null, push() {} });
  const bind = (url, msg) => PageState.prototype.onBinding.call(fakePage(url), typeof msg === 'string' ? msg : JSON.stringify(msg));

  it('keeps the position under the page\'s own origin, whatever the message says', async () => {
    bind('https://shop.example/cart?x=1', { op: 'pos', origin: 'https://elsewhere.example', fx: 0.3, fy: 0.6 });
    assert.deepEqual(t.pillPositions['https://shop.example'], { fx: 0.3, fy: 0.6 });
    assert.equal(t.pillPositions['https://elsewhere.example'], undefined);
    await waitFor(() => existsSync(file) && table()['https://shop.example'], { what: 'the write' });
  });

  it('ignores bad positions, odd origins and big messages', () => {
    const before = JSON.stringify(t.pillPositions);
    bind('https://shop.example/', { op: 'pos', fx: 2, fy: 0.5 });
    bind('https://shop.example/', { op: 'pos', fx: '0.5', fy: 0.5 });
    bind('https://shop.example/', { op: 'pos', fx: NaN, fy: 0.5 });
    bind('https://shop.example/', { op: 'pos', fx: 0.1, fy: 0.1, pad: 'x'.repeat(2000) });
    bind('about:blank', { op: 'pos', fx: 0.1, fy: 0.1 });
    bind('file:///tmp/x.html', { op: 'pos', fx: 0.1, fy: 0.1 });
    bind('https://shop.example/', 'not json');
    bind('https://shop.example/', 'null');
    assert.equal(JSON.stringify(t.pillPositions), before);
  });

  it('caps the table, dropping the least recently moved, and writes once per burst', async () => {
    const t0 = performance.now();
    for (let i = 0; i < 5000; i++) bind(`https://site${i}.example`, { op: 'pos', fx: 0.5, fy: 0.5 });
    const busy = performance.now() - t0;
    assert.ok(busy < 1000, `5000 messages took ${busy.toFixed(0)} ms of event loop`);
    const keys = Object.keys(t.pillPositions);
    assert.equal(keys.length, t.PILL_MAX);
    assert.equal(keys[keys.length - 1], 'https://site4999.example');
    assert.equal(t.pillPositions['https://site0.example'], undefined);
    const mtime = existsSync(file) ? statSync(file).mtimeMs : 0;
    await waitFor(() => existsSync(file) && Object.keys(table()).length === t.PILL_MAX, { what: 'the capped table on disk' });
    assert.ok(statSync(file).size < 20000, `file is ${statSync(file).size} bytes`);
    assert.ok(statSync(file).mtimeMs > mtime);
  });

  it('ignores an oversized pill file from before the cap', async () => {
    await sleep(700); // no write pending
    writeFileSync(file, JSON.stringify({ 'https://a.example': { fx: 0.1, fy: 0.1 }, pad: 'x'.repeat(2 << 20) }));
    t.readPill();
    assert.deepEqual(t.pillPositions, {});
    writeFileSync(file, JSON.stringify({ 'https://a.example': { fx: 0.1, fy: 0.1 }, 'javascript:x': { fx: 0, fy: 0 }, 'https://b.example': { fx: 9, fy: 0 } }));
    t.readPill();
    assert.deepEqual(t.pillPositions, { 'https://a.example': { fx: 0.1, fy: 0.1 } });
  });
});
