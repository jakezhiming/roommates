# Demo Shop

A small, made-up web shop that runs on your machine. roommates uses it for its demo GIF,
its screenshots and its browser tests, so none of them ever point at a real site or a real
account. Nothing in it is real: the products, the stores in the report and the orders are all
invented, and no payment is taken.

It needs only Python 3.9 or newer. No build step, no dependencies, and the pages load nothing
from the internet (no CDNs, no web fonts), so it works offline.

## Run it

```sh
python3 server.py              # http://127.0.0.1:8765/
python3 server.py --port 0     # any free port; the first line of output has the URL
PORT=9100 python3 server.py    # or take the port from $PORT
```

It only listens on 127.0.0.1. Stop it with Ctrl-C or `kill` (SIGTERM); either exits 0. If the
port is taken it exits 1 and says so.

## What's in it

| Page | What it is for |
|---|---|
| `/` | A grid of twelve products with category filters and sorting. Each card has an "Add to cart" button. |
| `/product?id=N` | One product with a quantity picker. An unknown id shows a "not found" state. |
| `/cart` | The cart, kept in `localStorage`, with quantity steppers, remove buttons and totals. |
| `/checkout` | A form with client-side validation: submit it empty to see nine errors. Card `4242 4242 4242 4242` passes; "Place order" waits about 0.6 s, then shows a confirmation with an order id. |
| `/reports` | A sales table that fills in waves: 0 rows, then 4 rows after about 0.4 s, then all 50 after about 1.5 s. |

The reports page is there to show why browser scripts should wait for the last thing, not the
first. A script that waits for "a row exists" sees 4 of 50 rows. When the table is done it sets
`data-state="complete"` (and `aria-busy="false"`), which is the condition to wait for:

```js
await page.locator('#report[data-state="complete"]').waitFor();
```

## API

| Endpoint | What it does |
|---|---|
| `GET /api/report-rows?offset=N&limit=N` | Report rows. Bigger pages take longer (about 0.3 s + 17 ms per row). The 50 rows are the same on every run. |
| `POST /api/order` | Takes `{"items": [{"id": 1, "qty": 2}]}`, waits about 0.6 s and returns `{"order_id": "DS-100231", "items": 2}`. Order ids count up from 100231 each time the server starts. An empty or malformed order gets a 400. |
| `GET /healthz` | Returns `ok`. Handy for `dev-server wait`. |

Both API endpoints take `?delay=SECONDS` to override the wait (0 to 5); the tests use `delay=0`.

## Stable selectors

Tests and demos can rely on these: `.card[data-product-id]`, `#add-to-cart`, `.cart-count`,
`#go-to-checkout`, the form fields by label, `#place-order`, `#confirmation`, `#order-id`,
`#report[data-state]` and `#report[data-rows]`.
