// One demo "session": stands in for one Claude Code session using the shared browser.
//
//   node session.mjs --id UUID --title "demo: cart" --shop http://127.0.0.1:8767 --mcp http://localhost:28510/mcp
//
// It does what a real session does, through the same tools: `browser-lock lock` (this process is
// the lease owner, via CLAUDE_PID), its own MCP client over HTTP, `browser_tabs` to select its
// marker tab, then the MCP's input tools, narrating each step with `browser-lock say`.
//
// demo.mjs drives it over stdin/stdout, one JSON object per line:
//   in:  {"do": "<plan>"}               run a plan (below)
//        {"do": "quit"}                 release the window and exit
//   out: {"ready": true, "key", "window", "target"} once its window is locked and on its start page
//        {"event": "<name>"}            moments demo.mjs times the human or a still by
//        {"done": "<plan>"}             the plan finished
import { spawnSync } from 'node:child_process';
import { createInterface } from 'node:readline';
import { mcpClient, readLease, sleep } from '../../tests/browser/helpers.mjs';

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith('--') ? [...acc, [a.slice(2), all[i + 1]]] : acc), []));
const { id, title, shop, mcp } = args;
const env = { ...process.env, CLAUDE_CODE_SESSION_ID: id, CLAUDE_PID: String(process.pid) };
const key = id.slice(0, 8);
const STEP = 550; // a pause after each step, so the narration can be read

const emit = (obj) => process.stdout.write(JSON.stringify(obj) + '\n');
const log = (...a) => process.stderr.write(`[${title}] ${a.join(' ')}\n`);

function lockCli(...a) {
  const r = spawnSync('browser-lock', a, { env, encoding: 'utf8', timeout: 30000 });
  if (r.status !== 0) throw new Error(`browser-lock ${a[0]} failed: ${r.stdout}${r.stderr}`);
  return r.stdout;
}
const say = (text) => lockCli('say', text);
const state = () => JSON.parse(lockCli('status', '--json')).state;

let client;
const call = async (tool, a) => {
  try {
    return await client.call(tool, a);
  } catch (e) {
    log(`${tool} failed: ${e.message}`);
    throw e;
  }
};
const click = (target, element) => call('browser_click', { target, element });
const type = (target, element, text) => call('browser_type', { target, element, text });
const go = (path) => call('browser_navigate', { url: shop + path });
const waitText = (text) => call('browser_wait_for', { text, time: 15 });
const step = async (text) => { say(text); await sleep(STEP); };

// The plans. Each one is what a session's agent would do for its task.
const plans = {
  async checkout() {
    await step('Adding the desk lamp to the cart');
    await click('#add-to-cart', 'Add to cart');
    await sleep(STEP);
    await step('Opening checkout');
    await go('/checkout');
    await step('Filling the shipping form');
    await type('#email', 'Email', 'sam@example.com');
    await type('#name', 'Full name', 'Sam Rivera');
    await type('#address', 'Street address', '12 Harbour Street');
    await type('#city', 'City', 'Wellington');
    await type('#postcode', 'Postcode', '6011');
    await call('browser_select_option', { target: '#country', element: 'Country', values: ['New Zealand'] });
    await step('Entering the test card');
    await type('#card', 'Card number', '4242 4242 4242 4242');
    await type('#expiry', 'Expiry', '12/29');
    await type('#cvc', 'CVC', '123');
    await step('Placing the order');
    await click('#place-order', 'Place order');
    await step('Waiting for the confirmation');
    await waitText('your order is placed');
    await step('Order placed: checking the confirmation');
    await click('#confirmation a.btn', 'Continue shopping');
    await step('Checking the cart is empty now');
    await click('.cart-link', 'Cart');
    await waitText('Your cart is empty');
    await step('Cart is empty: checkout test passed');
  },

  async reports() {
    await sleep(900); // start a beat after the others, so the three don't move in step
    await step('Opening the November sales report');
    await go('/reports');
    say('Waiting for all 50 rows');
    await waitText('All 50 rows loaded');
    await sleep(STEP);
    say('Comparing the stores');
    emit({ event: 'comparing' });
    // Keep working until the human takes over, then wait for them to hand back.
    for (let row = 1; row <= 40 && state() === 'locked'; row += 3) {
      // A human click that lands during the hover can re-render the table; carry on if so.
      await call('browser_hover', { target: `#report-body tr:nth-child(${row})`, element: `row ${row}` }).catch(() => {});
      await sleep(650);
    }
    const end = Date.now() + 30000;
    while (state() !== 'locked' && Date.now() < end) await sleep(150);
    await step('Thanks. Reloading the report');
    await click('#reload', 'Reload');
    say('Waiting for all 50 rows');
    await waitText('All 50 rows loaded');
    await step('All 50 rows in: totals match');
  },

  async cart() {
    await sleep(400);
    await step('Showing only Home products');
    await click('#categories button:has-text("Home")', 'Home filter');
    await step('Adding the planter and the candle');
    await click('[aria-label="Add Terracotta Planter to cart"]', 'Add Terracotta Planter to cart');
    await sleep(300);
    await click('[aria-label="Add Soy Candle to cart"]', 'Add Soy Candle to cart');
    await step('Opening the cart');
    await click('.cart-link', 'Cart');
    await step('Setting the planter to 2');
    await click('[aria-label="Increase quantity of Terracotta Planter"]', 'Increase quantity');
    await sleep(STEP);
    await step('Removing the candle');
    await click('[aria-label="Remove Soy Candle"]', 'Remove Soy Candle');
    await sleep(STEP);
    await step('Opening checkout');
    await click('#go-to-checkout', 'Go to checkout');
    await step('Checking the order summary');
    await waitText('Order summary');
    await call('browser_hover', { target: '#checkout-summary', element: 'Order summary' });
    await sleep(STEP);
    await step('Summary matches the cart: test passed');
  },

  // For the close-up still: one click on the shop page, announced first so demo.mjs can start
  // capturing just before it.
  async closeup() {
    await go('/');
    await step('Adding the wool throw to the cart');
    emit({ event: 'about-to-click' });
    await sleep(500);
    await click('[aria-label="Add Wool Throw to cart"]', 'Add Wool Throw to cart');
  },
};

async function main() {
  lockCli('lock', '--title', title);
  const marker = readLease(env, key)?.marker;
  client = await mcpClient(mcp, `demo-${key}`);
  // A new MCP connection starts on whatever tab Chrome lists first: select our marker tab.
  const { text } = await call('browser_tabs', { action: 'list' });
  const line = text.split('\n').find((l) => l.includes(marker));
  if (!line) throw new Error(`marker ${marker} not in the tab list:\n${text}`);
  await call('browser_tabs', { action: 'select', index: Number(line.match(/(\d+)/)[1]) });
  const start = { checkout: '/product?id=3', reports: '/', cart: '/' }[args.plan] || '/';
  await go(start);
  say({ checkout: 'Starting the checkout test', reports: 'Starting the report check', cart: 'Starting the cart test' }[args.plan] || '');
  const lease = readLease(env, key);
  emit({ ready: true, key, window: lease.window_id, target: lease.target });

  for await (const raw of createInterface({ input: process.stdin })) {
    const msg = JSON.parse(raw);
    if (msg.do === 'quit') break;
    try {
      await plans[msg.do]();
      emit({ done: msg.do });
    } catch (e) {
      emit({ failed: msg.do, error: e.message });
    }
  }
  await client.close();
  lockCli('stop');
  process.exit(0); // stdin and the MCP's keep-alive socket would hold the process open
}

main().catch((e) => {
  log(e.stack || e.message);
  emit({ failed: 'start', error: e.message });
  process.exit(1);
});
