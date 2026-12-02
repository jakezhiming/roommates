// roommates-browser overlay. init-page.js loads it into every document of every page the shared
// Playwright MCP sees, in an isolated world named "roommates-overlay": it shares the DOM with the
// page but not its JavaScript, so page scripts can't see `__roommates` or the binding.
//
// It draws nothing and blocks nothing until the MCP process (init-page.js) tells it that this
// page's window is leased by a Claude Code session (`browser-lock lock`):
//   locked    thin orange frame, an orange pill (session title, "Claude: <step>", Take control),
//             the human's mouse, wheel, touch and keys are kept from the page, and an orange
//             cursor shows where the agent clicks
//   unlocked  green pill with "Hand back"; the page is the human's
//   off       nothing (no lease, or the MCP went quiet for HEARTBEAT_STALE_MS)
//
// The agent's input gets through because init-page.js wraps Playwright's input methods and holds
// a "pass" on this page for the length of each call (hold(holder, 'pass', ms)). Without the
// wrapper (wrapped: false) the lock is visual only: nothing is blocked, so nothing breaks.
//
// One closed shadow root under <html>, aria-hidden, created on first use after load, so it stays
// out of accessibility snapshots and hydration. The cursor is off for one page with
// <html data-roommates-cursor="off">. Top frame only.
(() => {
  'use strict';
  if (window.top !== window) return;
  const API = '__roommates';
  if (Object.prototype.hasOwnProperty.call(window, API)) return; // already here (another connection's copy)
  const BINDING = '__roommatesBrowser';
  const HEARTBEAT_STALE_MS = 6000;
  const ORANGE = '217, 119, 87';
  const SETTLE = 60; // a mouse move with no follow-up within this many ms is automation's

  const now = () => performance.now();
  let st = { state: 'off', title: '', say: '', wrapped: false, cursor: true, pos: null };
  let staleTimer; // turns the state off when the MCP stops sending heartbeats
  const holds = { pass: new Map(), hide: new Map() }; // holder -> until (performance.now)
  const stats = { blocked: 0, cursorDraws: 0, rings: 0, boxes: 0, pillEvents: 0 };
  let blockedAt = -1e9;
  let agentPoint = null; // last point the agent's mouse went to (kept clear of the shield)

  const holding = (kind) => {
    const t = now();
    for (const [h, until] of holds[kind]) {
      if (until > t) return true;
      holds[kind].delete(h);
    }
    return false;
  };
  const effective = () => st.state;
  const isLocked = () => effective() === 'locked';
  const shieldUp = () => isLocked() && st.wrapped && !holding('pass');
  const send = (msg) => {
    try {
      const fn = window[BINDING];
      if (typeof fn === 'function') fn(JSON.stringify(msg));
    } catch {}
  };

  // ------------------------------------------------------------------------------------------
  // DOM (created on first use, after load)
  // ------------------------------------------------------------------------------------------
  let host, root, shield, frame, pill, titleEl, msgEl, resetBtn, actionBtn, arrow, arrowTimer;
  let ready = document.readyState === 'complete';
  if (!ready) {
    const go = () => { if (!ready) { ready = true; render(); } };
    addEventListener('load', go, { once: true });
    // Don't wait for slow images forever; hydration is normally done well before this.
    addEventListener('DOMContentLoaded', () => setTimeout(go, 1500), { once: true });
  }

  const CSS = `
    :host { all: initial; }
    * { box-sizing: border-box; }
    .shield { position: fixed; inset: 0; pointer-events: none; background: transparent; }
    .shield.up { pointer-events: auto; cursor: not-allowed; }
    .frame { position: fixed; inset: 0; pointer-events: none; border: 3px solid rgba(${ORANGE}, .9); }
    .frame.blocked { border-color: rgba(250, 204, 21, .95); }
    .pill { position: fixed; left: 0; top: 0; display: flex; align-items: center; gap: 8px; max-width: min(640px, calc(100vw - 20px));
      padding: 6px 6px 6px 10px; border-radius: 999px; pointer-events: auto; user-select: none; cursor: grab;
      font: 500 13px/1.25 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #fff;
      background: rgba(184, 84, 52, .93); box-shadow: 0 2px 10px rgba(0, 0, 0, .25), inset 0 0 0 1px rgba(255, 255, 255, .25); }
    .pill.human { background: rgba(22, 128, 61, .93); }
    .pill.blocked { background: rgba(250, 204, 21, .96); color: #1c1917; }
    .pill.dragging { cursor: grabbing; }
    .pill.passing { pointer-events: none; }
    .grip { width: 8px; height: 14px; opacity: .6; flex: none;
      background-image: radial-gradient(currentColor 1.2px, transparent 1.4px); background-size: 4px 4.6px; }
    .dot { width: 9px; height: 9px; border-radius: 50%; background: currentColor; flex: none; animation: pulse 1.4s ease-in-out infinite; }
    .pill.human .dot { animation: none; }
    .text { display: flex; flex-direction: column; min-width: 0; }
    .title { font-size: 11px; opacity: .85; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .title:empty { display: none; }
    .msg { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    button { all: unset; flex: none; cursor: pointer; border-radius: 999px; font: 600 12.5px/1 system-ui, sans-serif; }
    .action { padding: 7px 12px; background: rgba(255, 255, 255, .92); color: rgb(150, 62, 34); }
    .pill.human .action { color: rgb(20, 105, 52); }
    .pill.blocked .action { background: #1c1917; color: #fff; }
    .action:hover { background: #fff; }
    .reset { width: 24px; height: 24px; text-align: center; line-height: 24px; font-size: 15px; background: rgba(255, 255, 255, .2); }
    .reset[hidden] { display: none; }
    .arrow { position: fixed; left: 0; top: 0; width: 28px; height: 28px; opacity: 0; pointer-events: none;
      transition: transform 140ms ease-out, opacity 100ms;
      filter: drop-shadow(0 0 3px rgba(${ORANGE}, 1)) drop-shadow(0 0 10px rgba(${ORANGE}, .9)); }
    .arrow.out { transition: transform 140ms ease-out, opacity 300ms; }
    .ring { position: fixed; width: 28px; height: 28px; margin: -14px 0 0 -14px; border-radius: 50%; pointer-events: none;
      background: rgba(${ORANGE}, .45); box-shadow: 0 0 0 2px rgba(${ORANGE}, .9); animation: ring 500ms ease-out forwards; }
    .box { position: fixed; pointer-events: none; outline: 2px solid rgba(${ORANGE}, .9); outline-offset: 1px; border-radius: 4px;
      animation: fade 800ms ease-out forwards; }
    @keyframes ring { from { transform: scale(.4); opacity: 1 } to { transform: scale(1.5); opacity: 0 } }
    @keyframes fade { 0%, 40% { opacity: 1 } 100% { opacity: 0 } }
    @keyframes pulse { 0%, 100% { opacity: 1 } 50% { opacity: .45 } }
  `;

  function ensure() {
    if (host && host.isConnected) return true;
    if (!ready || !document.documentElement) return false;
    if (!host) {
      host = document.createElement('roommates-overlay');
      host.setAttribute('aria-hidden', 'true');
      host.style.cssText = 'all: initial !important; position: fixed !important; inset: 0 !important; z-index: 2147483647 !important;' +
        ' pointer-events: none !important; contain: strict !important; display: block !important;';
      root = host.attachShadow({ mode: 'closed' });
      root.innerHTML = `<style>${CSS}</style><div class="shield"></div><div class="frame" hidden></div>
        <div class="pill" hidden><span class="grip"></span><span class="dot"></span>
        <span class="text"><span class="title"></span><span class="msg"></span></span>
        <button class="reset" title="Put the pill back" hidden>↺</button><button class="action"></button></div>
        <svg class="arrow" viewBox="0 0 24 24"><path d="M4 2 L4 19 L8.5 15 L11.5 21.5 L14.2 20.3 L11.2 13.8 L17.5 13.8 Z"
        fill="rgb(${ORANGE})" stroke="#fff" stroke-width="1.8" stroke-linejoin="round"/></svg>`;
      shield = root.querySelector('.shield');
      frame = root.querySelector('.frame');
      pill = root.querySelector('.pill');
      titleEl = root.querySelector('.title');
      msgEl = root.querySelector('.msg');
      resetBtn = root.querySelector('.reset');
      actionBtn = root.querySelector('.action');
      arrow = root.querySelector('.arrow');
    }
    document.documentElement.appendChild(host);
    return true;
  }

  // Pill position: fractions of the free space (0.5, 0) = top centre. Remembered per origin by
  // the MCP process, never in the page's own storage.
  let pos = { fx: 0.5, fy: 0 };
  const MARGIN = 10;
  function placePill() {
    const r = pill.getBoundingClientRect();
    const freeW = Math.max(0, innerWidth - 2 * MARGIN - r.width);
    const freeH = Math.max(0, innerHeight - 2 * MARGIN - r.height);
    pill.style.transform = `translate(${Math.round(MARGIN + pos.fx * freeW)}px, ${Math.round(MARGIN + pos.fy * freeH)}px)`;
    resetBtn.hidden = Math.abs(pos.fx - 0.5) < 0.002 && pos.fy < 0.002;
  }
  addEventListener('resize', () => { if (pill && !pill.hidden) placePill(); }, { passive: true });

  function shieldClip() {
    // Leave a 2x2 px hole where the agent's mouse is, so the page under it keeps its hover
    // state when the shield comes back after an action (Chrome re-checks hover after layout).
    if (!agentPoint) return 'none';
    const x = Math.round(agentPoint.x), y = Math.round(agentPoint.y);
    return `polygon(evenodd, 0 0, 100% 0, 100% 100%, 0 100%, 0 0, ${x - 1}px ${y - 1}px, ${x + 1}px ${y - 1}px, ${x + 1}px ${y + 1}px, ${x - 1}px ${y + 1}px, ${x - 1}px ${y - 1}px)`;
  }

  // Write to the DOM only what changed: render runs on every action and heartbeat, and a
  // needless write (even of the same text) costs the page a layout, and Playwright a frame.
  const shown = new Map();
  const put = (key, value, apply) => {
    if (shown.get(key) === value) return false;
    shown.set(key, value);
    apply(value);
    return true;
  };

  let renderTimer;
  function render() {
    clearTimeout(renderTimer);
    const state = effective();
    if (state === 'off') {
      if (host && host.isConnected) host.remove();
      return;
    }
    const fresh = !(host && host.isConnected);
    if (!ensure()) return;
    if (fresh) shown.clear();
    put('visibility', holding('hide') ? 'hidden' : 'visible', (v) => host.style.setProperty('visibility', v, 'important'));
    const locked = state === 'locked';
    const blocked = locked && now() - blockedAt < 1500;
    put('shield', shieldUp(), (up) => shield.classList.toggle('up', up)); // pointer-events only: no layout, no paint
    if (shieldUp()) put('clip', shieldClip(), (v) => { shield.style.clipPath = v; });
    put('frame', locked, (v) => { frame.hidden = !v; });
    put('frameBlocked', blocked, (v) => frame.classList.toggle('blocked', v));
    put('pill', true, () => { pill.hidden = false; });
    put('human', !locked, (v) => pill.classList.toggle('human', v));
    put('blocked', blocked, (v) => pill.classList.toggle('blocked', v));
    put('passing', locked && holding('pass'), (v) => pill.classList.toggle('passing', v));
    let resized = put('title', st.title || '', (v) => { titleEl.textContent = v; });
    const msg = !locked ? 'You have control'
      : blocked ? 'Claude is driving this window. Take control to use it.'
        : st.say ? `Claude: ${st.say}` : 'Claude is driving this window';
    resized = put('msg', msg, (v) => { msgEl.textContent = v; }) || resized;
    resized = put('action', locked ? 'Take control' : 'Hand back', (v) => { actionBtn.textContent = v; }) || resized;
    if (put('pos', `${pos.fx},${pos.fy}`, () => {}) || resized || fresh) placePill();
    // Re-render when the next hold or the blocked flash runs out.
    let next = Infinity;
    for (const kind of ['pass', 'hide']) for (const until of holds[kind].values()) next = Math.min(next, until + 5);
    if (blocked) next = Math.min(next, blockedAt + 1505);
    if (next < Infinity) renderTimer = setTimeout(render, Math.max(10, next - now()));
  }

  // ------------------------------------------------------------------------------------------
  // Input: the shield, the pill, the cursor
  // ------------------------------------------------------------------------------------------
  const BLOCKED_EVENTS = [
    'pointerdown', 'pointerup', 'pointermove', 'pointerover', 'pointerout', 'pointerenter', 'pointerleave', 'pointercancel',
    'mousedown', 'mouseup', 'mousemove', 'mouseover', 'mouseout', 'mouseenter', 'mouseleave',
    'click', 'dblclick', 'auxclick', 'contextmenu', 'wheel',
    'touchstart', 'touchmove', 'touchend', 'touchcancel',
    'keydown', 'keyup', 'keypress', 'beforeinput', 'paste', 'cut', 'drop', 'dragover', 'dragstart',
  ];
  const ALERTS = new Set(['mousedown', 'keydown', 'wheel', 'touchstart', 'pointerdown', 'paste', 'drop']);

  let drag = null; // {x, y, fx, fy, moved, button}
  function inRect(el, x, y) {
    if (!el || el.hidden) return false;
    const r = el.getBoundingClientRect();
    return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
  }
  const isPointerish = (e) => e.type.startsWith('pointer') || e.type.startsWith('mouse') || e.type === 'click' || e.type === 'contextmenu';
  function pillEvent(e) {
    // True when the event is the pill's: handled here (pointer events; canceling pointerdown
    // suppresses the mouse events that would follow) and kept from the page.
    if (drag !== null && isPointerish(e)) return true;
    if (!pill || pill.hidden || !host || e.target !== host || !('clientX' in e)) return false;
    return inRect(pill, e.clientX, e.clientY);
  }
  function onPill(e) {
    stats.pillEvents++;
    if (e.type === 'contextmenu') { pos = { fx: 0.5, fy: 0 }; savePos(); placePill(); return; }
    if (e.type === 'pointerdown' && e.button === 0) {
      drag = { x: e.clientX, y: e.clientY, fx: pos.fx, fy: pos.fy, moved: false };
      return;
    }
    if (e.type === 'pointermove' && drag) {
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
      drag.moved = true;
      pill.classList.add('dragging');
      const r = pill.getBoundingClientRect();
      const freeW = Math.max(1, innerWidth - 2 * MARGIN - r.width), freeH = Math.max(1, innerHeight - 2 * MARGIN - r.height);
      pos = { fx: Math.min(1, Math.max(0, drag.fx + dx / freeW)), fy: Math.min(1, Math.max(0, drag.fy + dy / freeH)) };
      placePill();
      return;
    }
    if ((e.type === 'pointerup' || e.type === 'pointercancel') && drag) {
      const d = drag;
      drag = null;
      pill.classList.remove('dragging');
      if (d.moved) { savePos(); return; }
      if (inRect(actionBtn, e.clientX, e.clientY)) toggle();
      else if (inRect(resetBtn, e.clientX, e.clientY)) { pos = { fx: 0.5, fy: 0 }; savePos(); placePill(); }
    }
  }
  function savePos() {
    send({ op: 'pos', fx: pos.fx, fy: pos.fy }); // the MCP process knows the page's origin
  }
  function toggle() {
    const want = isLocked() ? 'unlocked' : 'locked';
    send({ op: 'set', state: want });
    // Flip at once; the MCP process confirms. If it is gone, the human still gets the page.
    st = { ...st, state: want };
    render();
  }

  // The cursor: draws only while locked, for input that arrives inside a pass (the agent's for
  // sure). Without the wrapper (wrapped: false) it falls back to telling the agent by timing: a
  // real mouse sends a stream of moves ~8-16 ms apart, automation sends one isolated move and
  // presses at that same point. It never delays anything: it only watches events.
  let lastMove = { t: -1e9, x: -1, y: -1, gap: Infinity };
  let lastReal = -1e9;
  let settleTimer;
  const cursorOn = () => st.cursor !== false && document.documentElement?.dataset.roommatesCursor !== 'off' && isLocked();
  function point(x, y) {
    if (!ensure()) return;
    stats.cursorDraws++;
    arrow.style.transform = `translate(${x - 4}px, ${y - 2}px)`;
    arrow.classList.remove('out');
    arrow.style.opacity = '1';
    clearTimeout(arrowTimer);
    arrowTimer = setTimeout(() => { arrow.classList.add('out'); arrow.style.opacity = '0'; }, 700);
  }
  function flash(cls, style, ms) {
    if (!ensure()) return;
    const el = document.createElement('div');
    el.className = cls;
    Object.assign(el.style, style);
    root.appendChild(el);
    setTimeout(() => el.remove(), ms);
  }
  function cursor(e) {
    if (!cursorOn()) return;
    const agent = holding('pass');
    if (!agent && st.wrapped) return; // the human's input; the shield handles it
    const t = now();
    if (e.type === 'mousemove') {
      const gap = t - lastMove.t;
      lastMove = { t, x: e.clientX, y: e.clientY, gap };
      clearTimeout(settleTimer);
      if (agent) { point(e.clientX, e.clientY); return; }
      if (gap < SETTLE) { lastReal = t; return; }
      const { x, y } = lastMove;
      settleTimer = setTimeout(() => { if (lastMove.t === t) point(x, y); }, SETTLE);
    } else if (e.type === 'mousedown') {
      const x = e.clientX, y = e.clientY;
      if (!agent) {
        const isolatedMoveHere = t - lastMove.t < SETTLE && lastMove.gap >= SETTLE && lastMove.x === x && lastMove.y === y;
        if (!isolatedMoveHere) { lastReal = t; return; }
        clearTimeout(settleTimer);
      }
      point(x, y);
      stats.rings++;
      flash('ring', { left: `${x}px`, top: `${y}px` }, 550);
    } else if (e.type === 'focusin') {
      // fill() focuses without moving the mouse: outline the field instead.
      const el = e.target;
      if ((!agent && t - lastReal < 400) || !(el instanceof Element)) return;
      if (!el.matches('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) return;
      const r = el.getBoundingClientRect();
      if (!r.width) return;
      stats.boxes++;
      flash('box', { left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` }, 850);
    }
  }

  function onInput(e) {
    if (!e.isTrusted) return; // the page's own synthetic events, and Playwright's dispatchEvent
    if (pillEvent(e)) {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (e.type.startsWith('pointer') || e.type === 'contextmenu') onPill(e);
      return;
    }
    if (holding('pass') && e.type === 'mousemove') agentPoint = { x: e.clientX, y: e.clientY };
    if (!shieldUp()) {
      if (e.type === 'mousemove' || e.type === 'mousedown') cursor(e);
      return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
    stats.blocked++;
    if (ALERTS.has(e.type)) {
      const first = now() - blockedAt >= 1500;
      blockedAt = now();
      if (first) render();
    }
  }
  for (const type of BLOCKED_EVENTS) addEventListener(type, onInput, { capture: true, passive: false });
  addEventListener('focusin', (e) => { if (e.isTrusted || holding('pass')) cursor(e); }, { capture: true, passive: true });

  // ------------------------------------------------------------------------------------------
  // The API the MCP process calls (Runtime.evaluate into this isolated world)
  // ------------------------------------------------------------------------------------------
  const api = Object.freeze({
    // State from init-page.js: {state, title, say, wrapped, cursor, pos, holder?, pass?}
    set(next) {
      if (!next || typeof next !== 'object') return false;
      st = {
        state: next.state === 'locked' || next.state === 'unlocked' ? next.state : 'off',
        title: String(next.title || ''),
        say: String(next.say || ''),
        wrapped: !!next.wrapped,
        cursor: next.cursor !== false,
        pos: next.pos || null,
      };
      clearTimeout(staleTimer);
      if (st.state !== 'off') staleTimer = setTimeout(() => { st = { ...st, state: 'off' }; render(); }, HEARTBEAT_STALE_MS);
      if (next.pos && !drag) pos = { fx: +next.pos.fx || 0, fy: +next.pos.fy || 0 };
      if (next.holder) {
        if (next.pass > 0) holds.pass.set(String(next.holder), now() + next.pass);
        else holds.pass.delete(String(next.holder));
      }
      render();
      return true;
    },
    // Hold a pass (agent input gets through) or hide (screenshots) for ms; 0 releases.
    hold(holder, kind, ms) {
      if (!holds[kind]) return false;
      if (ms > 0) holds[kind].set(String(holder), now() + ms);
      else holds[kind].delete(String(holder));
      render();
      return true;
    },
    // For tests and debugging: what the overlay thinks, and where the pill's button is.
    info() {
      const rect = (el) => {
        if (!el || el.hidden || !host || !host.isConnected) return null;
        const r = el.getBoundingClientRect();
        return { x: r.x, y: r.y, width: r.width, height: r.height };
      };
      return {
        state: effective(), shield: shieldUp(), pass: holding('pass'), hide: holding('hide'), drawn: !!(host && host.isConnected),
        say: st.say, title: st.title, wrapped: st.wrapped, pill: rect(pill), button: rect(actionBtn), reset: rect(resetBtn), ...stats,
      };
    },
  });
  Object.defineProperty(window, API, { value: api, enumerable: false, configurable: false, writable: false });
  send({ op: 'hello' });
})();
