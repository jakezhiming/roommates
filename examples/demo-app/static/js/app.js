// Demo Shop pages. One script; each page runs the part named by <body data-page="...">.
"use strict";

(function (shop) {
  const $ = (sel, root) => (root || document).querySelector(sel);
  const el = (tag, props, children) => {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const child of [].concat(children || [])) node.append(child);
    return node;
  };

  // ---- Cart (localStorage, keyed by product id) ----------------------------------------------

  const CART_KEY = "demo-shop:cart";
  const FREE_SHIPPING_FROM = 50;
  const SHIPPING = 5;

  const cart = {
    read() {
      try {
        const data = JSON.parse(localStorage.getItem(CART_KEY) || "{}");
        return data && typeof data === "object" ? data : {};
      } catch (e) {
        return {};
      }
    },
    write(data) {
      try {
        localStorage.setItem(CART_KEY, JSON.stringify(data));
      } catch (e) {
        /* private mode: the cart lasts for this page only */
      }
      updateCount();
    },
    add(id, qty) {
      const data = cart.read();
      data[id] = Math.min(99, (data[id] || 0) + (qty || 1));
      cart.write(data);
    },
    set(id, qty) {
      const data = cart.read();
      if (qty > 0) data[id] = Math.min(99, qty);
      else delete data[id];
      cart.write(data);
    },
    clear() {
      cart.write({});
    },
    lines() {
      const data = cart.read();
      return Object.keys(data)
        .map((id) => ({ product: shop.byId(id), qty: Number(data[id]) || 0 }))
        .filter((l) => l.product && l.qty > 0);
    },
    count() {
      return cart.lines().reduce((n, l) => n + l.qty, 0);
    },
    totals() {
      const subtotal = cart.lines().reduce((s, l) => s + l.product.price * l.qty, 0);
      const shipping = subtotal === 0 || subtotal >= FREE_SHIPPING_FROM ? 0 : SHIPPING;
      return { subtotal, shipping, total: subtotal + shipping };
    },
  };

  function updateCount() {
    const badge = $(".cart-count");
    if (!badge) return;
    const n = cart.count();
    badge.textContent = String(n);
    badge.dataset.count = String(n);
    badge.parentElement.setAttribute("aria-label", `Cart, ${n} item${n === 1 ? "" : "s"}`);
  }

  let toastTimer;
  function toast(message) {
    let node = $(".toast");
    if (!node) {
      node = el("div", { className: "toast", role: "status" });
      document.body.append(node);
    }
    node.textContent = message;
    node.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => node.classList.remove("show"), 2200);
  }

  function qtyControl(value, onChange, label) {
    const out = el("output", { textContent: String(value) });
    out.setAttribute("aria-live", "polite");
    const minus = el("button", { type: "button", textContent: "−", title: "Fewer" });
    const plus = el("button", { type: "button", textContent: "+", title: "More" });
    minus.setAttribute("aria-label", `Decrease quantity of ${label}`);
    plus.setAttribute("aria-label", `Increase quantity of ${label}`);
    const wrap = el("div", { className: "qty" }, [minus, out, plus]);
    const set = (v) => {
      out.textContent = String(v);
      onChange(v);
    };
    minus.addEventListener("click", () => set(Math.max(0, Number(out.textContent) - 1)));
    plus.addEventListener("click", () => set(Math.min(99, Number(out.textContent) + 1)));
    return wrap;
  }

  // ---- Shop: product list -------------------------------------------------------------------

  function productCard(p) {
    const title = el("a", { className: "card-title", href: `/product?id=${p.id}`, textContent: p.name });
    const add = el("button", { type: "button", className: "btn btn-secondary", textContent: "Add to cart" });
    add.setAttribute("aria-label", `Add ${p.name} to cart`);
    add.addEventListener("click", () => {
      cart.add(p.id, 1);
      toast(`Added ${p.name} to your cart`);
    });
    const card = el("article", { className: "card" }, [
      shop.artTile(p, { label: false }),
      el("div", { className: "card-body" }, [title, el("span", { className: "card-meta", textContent: p.blurb })]),
      el("div", { className: "card-foot" }, [el("span", { className: "price", textContent: shop.money(p.price) }), add]),
    ]);
    card.dataset.productId = String(p.id);
    return card;
  }

  function initShop() {
    const grid = $("#products");
    const chips = $("#categories");
    const sort = $("#sort");
    const count = $("#product-count");
    const categories = ["All"].concat(Array.from(new Set(shop.products.map((p) => p.category))).sort());
    let active = "All";

    for (const name of categories) {
      const chip = el("button", { type: "button", className: "chip", textContent: name });
      chip.setAttribute("aria-pressed", String(name === active));
      chip.addEventListener("click", () => {
        active = name;
        for (const c of chips.children) c.setAttribute("aria-pressed", String(c === chip));
        render();
      });
      chips.append(chip);
    }
    sort.addEventListener("change", render);

    function render() {
      let list = shop.products.filter((p) => active === "All" || p.category === active);
      if (sort.value === "price-asc") list = list.slice().sort((a, b) => a.price - b.price);
      if (sort.value === "price-desc") list = list.slice().sort((a, b) => b.price - a.price);
      if (sort.value === "name") list = list.slice().sort((a, b) => a.name.localeCompare(b.name));
      grid.replaceChildren(...list.map(productCard));
      count.textContent = `${list.length} product${list.length === 1 ? "" : "s"}`;
    }
    render();
  }

  // ---- Product detail -----------------------------------------------------------------------

  function initProduct() {
    const root = $("#product");
    const p = shop.byId(new URLSearchParams(location.search).get("id"));
    if (!p) {
      document.title = "Not found - Demo Shop";
      root.replaceChildren(
        el("div", { className: "empty" }, [
          el("h2", { textContent: "That product doesn't exist" }),
          el("p", { textContent: "It may have been a typo in the link." }),
          el("a", { className: "btn btn-primary", href: "/", textContent: "Back to the shop" }),
        ]),
      );
      return;
    }
    document.title = `${p.name} - Demo Shop`;
    let qty = 1;
    const add = el("button", { type: "button", className: "btn btn-primary", id: "add-to-cart", textContent: "Add to cart" });
    add.addEventListener("click", () => {
      cart.add(p.id, qty);
      toast(`Added ${qty} × ${p.name} to your cart`);
    });
    const qtyBox = qtyControl(qty, (v) => {
      qty = Math.max(1, v);
      qtyBox.querySelector("output").textContent = String(qty);
    }, p.name);
    const facts = el("dl", { className: "facts" });
    for (const [k, v] of Object.entries(p.facts)) facts.append(el("dt", { textContent: k }), el("dd", { textContent: v }));
    root.replaceChildren(
      el("div", { className: "detail" }, [
        shop.artTile(p),
        el("div", {}, [
          el("p", { className: "eyebrow", textContent: p.category }),
          el("h1", { textContent: p.name }),
          el("div", { className: "detail-price", textContent: shop.money(p.price) }),
          el("p", { className: "desc", textContent: p.description }),
          el("div", { className: "detail-actions" }, [qtyBox, add, el("a", { className: "btn btn-secondary", href: "/cart", textContent: "View cart" })]),
          facts,
        ]),
      ]),
    );
  }

  // ---- Cart ---------------------------------------------------------------------------------

  function summary(totals) {
    const dl = el("dl", { className: "sums" });
    const row = (label, value, cls) => {
      dl.append(el("dt", { textContent: label, className: cls || "" }), el("dd", { textContent: value, className: cls || "" }));
    };
    row("Subtotal", shop.money(totals.subtotal));
    row("Shipping", totals.shipping ? shop.money(totals.shipping) : "Free");
    row("Total", shop.money(totals.total), "total");
    return dl;
  }

  function emptyCart() {
    return el("div", { className: "empty" }, [
      el("h2", { textContent: "Your cart is empty" }),
      el("p", { textContent: "Have a look around the shop and add something you like." }),
      el("a", { className: "btn btn-primary", href: "/", textContent: "Browse products" }),
    ]);
  }

  function initCart() {
    const root = $("#cart");
    function render() {
      const lines = cart.lines();
      if (!lines.length) {
        root.replaceChildren(emptyCart());
        return;
      }
      const list = el("ul", { className: "line-items" });
      for (const { product: p, qty } of lines) {
        const remove = el("button", { type: "button", className: "link-btn", textContent: "Remove" });
        remove.setAttribute("aria-label", `Remove ${p.name}`);
        remove.addEventListener("click", () => {
          cart.set(p.id, 0);
          render();
        });
        const control = qtyControl(qty, (v) => {
          cart.set(p.id, v);
          render();
        }, p.name);
        const tile = shop.artTile(p, { label: false });
        list.append(
          el("li", { className: "line" }, [
            tile,
            el("div", {}, [
              el("a", { className: "line-name", href: `/product?id=${p.id}`, textContent: p.name }),
              el("div", { className: "line-sub", textContent: `${shop.money(p.price)} each` }),
              el("div", { className: "line-controls" }, [control, remove]),
            ]),
            el("div", { className: "line-total", textContent: shop.money(p.price * qty) }),
          ]),
        );
      }
      const totals = cart.totals();
      const note =
        totals.subtotal >= FREE_SHIPPING_FROM
          ? "Your order ships free."
          : `Add ${shop.money(FREE_SHIPPING_FROM - totals.subtotal)} more for free shipping.`;
      root.replaceChildren(
        el("div", { className: "layout-2" }, [
          el("section", { className: "panel" }, [el("h2", { textContent: `Items (${cart.count()})` }), list]),
          el("aside", { className: "panel sticky" }, [
            el("h2", { textContent: "Summary" }),
            summary(totals),
            el("a", { className: "btn btn-primary btn-block", href: "/checkout", id: "go-to-checkout", textContent: "Go to checkout" }),
            el("p", { className: "note", textContent: note }),
          ]),
        ]),
      );
    }
    render();
  }

  // ---- Checkout -----------------------------------------------------------------------------

  const rules = {
    email: (v) => (!v ? "Enter your email address." : /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v) ? "" : "That email address doesn't look right."),
    name: (v) => (v.trim().length >= 2 ? "" : "Enter the name for the delivery."),
    address: (v) => (v.trim().length >= 5 ? "" : "Enter a street address."),
    city: (v) => (v.trim() ? "" : "Enter a city."),
    postcode: (v) => (/^[A-Za-z0-9][A-Za-z0-9 -]{2,9}$/.test(v.trim()) ? "" : "Enter a postcode (3 to 10 letters or digits)."),
    country: (v) => (v ? "" : "Choose a country."),
    card: (v) => {
      const digits = v.replace(/[\s-]/g, "");
      if (!/^\d{16}$/.test(digits)) return "Enter the 16-digit card number.";
      return luhn(digits) ? "" : "That card number isn't valid. For this demo, use 4242 4242 4242 4242.";
    },
    expiry: (v) => {
      const m = /^(0[1-9]|1[0-2])\s*\/\s*(\d{2})$/.exec(v.trim());
      if (!m) return "Use MM/YY.";
      const now = new Date();
      const end = new Date(2000 + Number(m[2]), Number(m[1]), 1);
      return end > now ? "" : "That card has expired.";
    },
    cvc: (v) => (/^\d{3,4}$/.test(v.trim()) ? "" : "Enter the 3 or 4 digits on the back."),
  };

  function luhn(digits) {
    let sum = 0;
    for (let i = 0; i < digits.length; i++) {
      let d = Number(digits[digits.length - 1 - i]);
      if (i % 2 === 1) {
        d *= 2;
        if (d > 9) d -= 9;
      }
      sum += d;
    }
    return sum % 10 === 0;
  }

  function validateField(input) {
    const message = rules[input.name] ? rules[input.name](input.value) : "";
    const error = document.getElementById(`${input.id}-error`);
    if (error) error.textContent = message;
    input.setAttribute("aria-invalid", message ? "true" : "false");
    return !message;
  }

  function initCheckout() {
    const form = $("#checkout-form");
    const side = $("#checkout-summary");
    const page = $("#checkout");
    const lines = cart.lines();
    if (!lines.length) {
      page.classList.remove("layout-2");
      page.replaceChildren(emptyCart());
      return;
    }
    const mini = el("ul", { className: "mini-lines" });
    for (const { product: p, qty } of lines) {
      mini.append(
        el("li", { className: "mini-line" }, [
          shop.artTile(p, { label: false }),
          el("span", { textContent: `${p.name} × ${qty}` }),
          el("span", { className: "num", textContent: shop.money(p.price * qty) }),
        ]),
      );
    }
    side.append(mini, summary(cart.totals()));

    // Format the card number in groups of four as it is typed.
    const cardInput = $("#card");
    cardInput.addEventListener("input", () => {
      const digits = cardInput.value.replace(/\D/g, "").slice(0, 16);
      cardInput.value = digits.replace(/(\d{4})(?=\d)/g, "$1 ");
    });
    const expiry = $("#expiry");
    expiry.addEventListener("input", (e) => {
      if (e.inputType && e.inputType.startsWith("delete")) return;
      const digits = expiry.value.replace(/\D/g, "").slice(0, 4);
      expiry.value = digits.length > 2 ? `${digits.slice(0, 2)}/${digits.slice(2)}` : digits;
    });

    const inputs = Array.from(form.querySelectorAll("input, select"));
    const alertBox = $("#form-alert");
    const submit = $("#place-order");
    const fixMessage = (n) => `Please fix ${n} field${n === 1 ? "" : "s"} below.`;

    // Once the alert is up, keep its count in step with the fields as they get fixed.
    function refreshAlert() {
      if (alertBox.hidden) return;
      const n = inputs.filter((i) => i.getAttribute("aria-invalid") === "true").length;
      if (n) alertBox.textContent = fixMessage(n);
      else alertBox.hidden = true;
    }

    for (const input of inputs) {
      input.addEventListener("blur", () => {
        if (input.value || input.getAttribute("aria-invalid") === "true") validateField(input);
        refreshAlert();
      });
      input.addEventListener("input", () => {
        if (input.getAttribute("aria-invalid") === "true") validateField(input);
        refreshAlert();
      });
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const bad = inputs.filter((input) => !validateField(input));
      if (bad.length) {
        alertBox.hidden = false;
        alertBox.textContent = fixMessage(bad.length);
        bad[0].focus();
        return;
      }
      alertBox.hidden = true;
      submit.disabled = true;
      submit.replaceChildren(el("span", { className: "spinner" }), "Placing order…");
      const data = Object.fromEntries(new FormData(form));
      try {
        const res = await fetch("/api/order", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            email: data.email,
            name: data.name,
            items: cart.lines().map((l) => ({ id: l.product.id, qty: l.qty })),
          }),
        });
        const body = await res.json();
        if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
        showConfirmation(page, body.order_id, data.email, cart.totals());
        cart.clear();
      } catch (err) {
        alertBox.hidden = false;
        alertBox.textContent = `The order didn't go through (${err.message}). Please try again.`;
        submit.disabled = false;
        submit.replaceChildren("Place order");
      }
    });
  }

  function showConfirmation(page, orderId, email, totals) {
    document.title = "Order placed - Demo Shop";
    const tick = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    tick.setAttribute("viewBox", "0 0 64 64");
    tick.setAttribute("class", "tick");
    tick.setAttribute("aria-hidden", "true");
    tick.innerHTML = '<circle cx="32" cy="32" r="32" fill="#e3f1ec"/><path d="M20 33 l8 8 l16 -18" fill="none" stroke="#1f6f5c" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>';
    const id = el("span", { className: "order-id", id: "order-id", textContent: orderId });
    page.classList.remove("layout-2");
    const head = document.querySelector(".page-head");
    if (head) head.remove();
    page.replaceChildren(
      el("section", { className: "panel confirm", id: "confirmation" }, [
        tick,
        el("h1", { textContent: "Thanks, your order is placed" }),
        el("p", {}, ["Order ", id, ` for ${shop.money(totals.total)}.`]),
        el("p", { textContent: `A confirmation would go to ${email}, if this shop were real. Nothing was charged.` }),
        el("a", { className: "btn btn-primary", href: "/", textContent: "Continue shopping" }),
      ]),
    );
    window.scrollTo(0, 0);
  }

  // ---- Reports: rows arrive in waves --------------------------------------------------------

  function initReports() {
    const tbody = $("#report-body");
    const table = $("#report");
    const status = $("#report-status");
    const statusText = $("#report-status-text");
    const reload = $("#reload");
    const stats = {
      revenue: $("#stat-revenue"),
      orders: $("#stat-orders"),
      units: $("#stat-units"),
      aov: $("#stat-aov"),
    };
    const int = new Intl.NumberFormat("en-US");
    let rows = [];
    let run = 0;

    function setState(state, text) {
      table.dataset.state = state;
      table.setAttribute("aria-busy", state === "complete" ? "false" : "true");
      status.dataset.state = state;
      statusText.textContent = text;
    }

    function renderStats() {
      const sum = (k) => rows.reduce((s, r) => s + r[k], 0);
      const revenue = sum("revenue");
      const orders = sum("orders");
      stats.revenue.textContent = rows.length ? shop.money(revenue) : "—";
      stats.orders.textContent = rows.length ? int.format(orders) : "—";
      stats.units.textContent = rows.length ? int.format(sum("units")) : "—";
      stats.aov.textContent = orders ? shop.money(revenue / orders) : "—";
    }

    function append(newRows) {
      if (!rows.length) tbody.replaceChildren();
      for (const r of newRows) {
        const tr = el("tr", { className: "new" }, [
          el("td", { textContent: r.date }),
          el("td", { textContent: r.store }),
          el("td", { className: "r", textContent: int.format(r.orders) }),
          el("td", { className: "r", textContent: int.format(r.units) }),
          el("td", { className: "r", textContent: shop.money(r.revenue) }),
          el("td", { className: "r", textContent: String(r.returns) }),
        ]);
        tbody.append(tr);
      }
      rows = rows.concat(newRows);
      table.dataset.rows = String(rows.length);
      renderStats();
    }

    async function fetchRows(offset, limit) {
      const res = await fetch(`/api/report-rows?offset=${offset}&limit=${limit}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return res.json();
    }

    async function load() {
      const mine = ++run;
      rows = [];
      table.dataset.rows = "0";
      tbody.replaceChildren(el("tr", { className: "placeholder-row" }, [el("td", { colSpan: 6, textContent: "Loading report…" })]));
      renderStats();
      setState("loading", "Loading…");
      try {
        // First a quick page so something shows, then the rest. A script that reads the table
        // as soon as it sees rows gets 4 of them; wait for data-state="complete" instead.
        const first = await fetchRows(0, 4);
        if (mine !== run) return;
        append(first.rows);
        setState("partial", `${rows.length} of ${first.total} rows, loading more…`);
        const rest = await fetchRows(rows.length, first.total - rows.length);
        if (mine !== run) return;
        append(rest.rows);
        setState("complete", `All ${rows.length} rows loaded`);
      } catch (err) {
        if (mine !== run) return;
        setState("error", `Couldn't load the report (${err.message})`);
      }
    }

    reload.addEventListener("click", load);
    load();
  }

  // ---- Boot ---------------------------------------------------------------------------------

  const pages = { shop: initShop, product: initProduct, cart: initCart, checkout: initCheckout, reports: initReports };
  document.addEventListener("DOMContentLoaded", () => {
    updateCount();
    const page = document.body.dataset.page;
    for (const link of document.querySelectorAll(".nav a[data-nav]")) {
      if (link.dataset.nav === page) link.setAttribute("aria-current", "page");
    }
    if (pages[page]) pages[page]();
  });
  // Another tab changed the cart: keep the badge honest.
  window.addEventListener("storage", (e) => {
    if (e.key === CART_KEY) updateCount();
  });
})(window.DemoShop);
