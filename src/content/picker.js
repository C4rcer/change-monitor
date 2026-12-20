// Runs in a web page, and only after the user asked for it there: the
// background loads it with scripting.executeScript when "Watch one part" or
// "Watch this page" was pressed in Heron's popup for this tab.
//
// Two jobs:
//   1. let the user point at the part of the page to watch and click it
//      (on a touch screen: tap it, then tap it again or press "Watch this"),
//   2. show the result of adding a watch ("Heron is watching this part").
//
// It reads the clicked element's text and works out CSS selectors for it;
// nothing else on the page is read, changed or sent anywhere. The overlay
// lives in a closed shadow root and is styled only through the CSSOM
// (element.style), so page styles can not reach it and a strict
// Content-Security-Policy can not block it.
(() => {
  "use strict";
  if (globalThis.__heronPicker) return; // already loaded in this page; its listener below is still alive
  globalThis.__heronPicker = true;

  const ATTR = "data-heron-overlay";
  const XHTML = "http://www.w3.org/1999/xhtml";
  const ACCENT = "#0b6bcb";
  const FONT = "13px/1.45 system-ui, -apple-system, 'Segoe UI', sans-serif";
  const PANEL =
    "background:rgba(22,22,26,.97);color:#fff;font:" + FONT + ";border-radius:10px;" +
    "box-shadow:0 0 0 1px rgba(255,255,255,.16),0 8px 26px rgba(0,0,0,.4);";
  // Inline !important beats anything a page stylesheet can say about a div or a popover.
  const HOST_CSS = [
    "all:initial", "position:fixed", "inset:0", "width:auto", "height:auto", "margin:0", "padding:0", "border:0",
    "background:transparent", "overflow:visible", "display:block", "z-index:2147483647", "pointer-events:none",
    "opacity:1", "visibility:visible", "transform:none", "filter:none", "max-width:none", "max-height:none",
  ].map((d) => d + " !important").join(";");
  const BLOCKED = ["mousedown", "mouseup", "pointerdown", "pointerup", "dblclick", "auxclick", "contextmenu"];
  // A touch screen (Firefox for Android): no pointer that hovers, so nothing can be outlined before a tap,
  // and no arrow keys or Esc. Whether the pointer counts as coarse does not matter for that.
  const TOUCH = "(hover: none)";
  const TOUCHES = ["touchstart", "touchend"]; // kept from the page while picking, without stopping its scrolling

  let ui = null;
  let picking = false;
  let touch = false; // picking by touch: a tap only outlines, and buttons widen, narrow, save and cancel
  let bar = null; // those buttons, while picking by touch
  let chain = []; // the element under the pointer and its ancestors, innermost first
  let level = 0; // how far up the chain the selection was widened
  let frame = 0;
  let closeTimer = 0;
  let hintTop = false; // the hint sits at the top, out of the way of what is outlined
  let fitted = false; // the hint and the card are sized for a zoomed page (fitPanels)
  let every = "";

  // ------------------------------------------------------------------ overlay

  function make(tag, css, text) {
    const n = document.createElementNS(XHTML, tag);
    n.style.cssText = css;
    if (text != null) n.textContent = text;
    return n;
  }

  function build() {
    for (const old of document.querySelectorAll("[" + ATTR + "]")) old.remove(); // left by an older copy of this script
    const host = make("div", HOST_CSS);
    host.setAttribute(ATTR, "");
    const shadow = host.attachShadow({ mode: "closed" });
    const root = make("div", "position:fixed;inset:0;direction:ltr;pointer-events:none;text-align:left;");
    const box = make("div",
      "position:fixed;display:none;box-sizing:border-box;border:2px solid " + ACCENT + ";border-radius:4px;" +
      "background:rgba(11,107,203,.14);box-shadow:0 0 0 1px rgba(255,255,255,.7);pointer-events:none;");
    const tag = make("div",
      "position:fixed;display:none;max-width:min(420px,80vw);padding:3px 8px;border-radius:6px;background:" + ACCENT + ";" +
      "color:#fff;font:600 12px/16px system-ui,sans-serif;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;pointer-events:none;");
    const hint = make("div",
      PANEL + "position:fixed;left:50%;bottom:18px;transform:translateX(-50%);display:none;padding:8px 14px;" +
      "width:max-content;max-width:92vw;pointer-events:none;text-align:center;");
    const card = make("div",
      PANEL + "position:fixed;top:16px;right:16px;display:none;box-sizing:border-box;width:340px;max-width:calc(100vw - 32px);" +
      "padding:14px 16px;pointer-events:auto;");
    card.setAttribute("role", "status");
    root.append(box, tag, hint, card);
    shadow.append(root);
    document.documentElement.append(host);
    try {
      host.popover = "manual";
      host.showPopover(); // the top layer: above every z-index
    } catch {
      // Still a fixed overlay with the highest z-index.
    }
    ui = { host, box, tag, hint, card };
    fitted = false;
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", fitPanels);
      window.visualViewport.addEventListener("scroll", fitPanels);
    }
  }

  function teardown() {
    stopPicking();
    clearTimeout(closeTimer);
    if (ui) ui.host.remove();
    ui = null;
    if (window.visualViewport) {
      window.visualViewport.removeEventListener("resize", fitPanels);
      window.visualViewport.removeEventListener("scroll", fitPanels);
    }
  }

  // ------------------------------------------------------------ zoomed pages
  // Firefox for Android shows a page without a viewport tag zoomed out, and pinching zooms any page. Picking by
  // touch, the hint, the card and the label then keep their size on the screen and stay on the part shown.

  /** How much to enlarge what Heron shows so it looks its normal size: 1 unless the page is zoomed. */
  function zoomOf() {
    const vv = window.visualViewport;
    if (!vv || !matchMedia(TOUCH).matches || !(vv.scale > 0) || Math.abs(vv.scale - 1) < 0.05) return 1; // a card can show without picking first
    return 1 / vv.scale;
  }

  function fitPanels() {
    if (!ui) return;
    const z = zoomOf();
    const h = ui.hint.style;
    const c = ui.card.style;
    if (z === 1) {
      if (!fitted) return;
      fitted = false; // back to the plain layout of build() and pointAt()
      Object.assign(h, { left: "50%", right: "", transform: "translateX(-50%)", transformOrigin: "", maxWidth: "92vw",
        bottom: hintTop ? "auto" : "18px", top: hintTop ? "18px" : "auto" });
      Object.assign(c, { left: "", right: "16px", top: "16px", transform: "", transformOrigin: "", maxWidth: "calc(100vw - 32px)" });
      redraw();
      return;
    }
    fitted = true;
    const vv = window.visualViewport;
    const shown = vv.width * vv.scale; // the width on the screen, in the enlarged panels' own px
    // The hint: centered at the bottom (or the top) of what is shown.
    Object.assign(h, { transformOrigin: "0 0", maxWidth: Math.round(shown * 0.92) + "px", right: "auto", bottom: "auto",
      left: vv.offsetLeft + vv.width / 2 + "px" });
    if (hintTop) Object.assign(h, { top: vv.offsetTop + 18 * z + "px", transform: `scale(${z}) translateX(-50%)` });
    else Object.assign(h, { top: vv.offsetTop + vv.height - 18 * z + "px", transform: `scale(${z}) translate(-50%, -100%)` });
    // The card: at the top right of what is shown.
    Object.assign(c, { transformOrigin: "0 0", maxWidth: Math.round(shown - 32) + "px", right: "auto",
      left: vv.offsetLeft + vv.width - 16 * z + "px", top: vv.offsetTop + 16 * z + "px", transform: `scale(${z}) translateX(-100%)` });
    redraw();
  }

  // ------------------------------------------------------------------ picking

  function current() {
    return chain[Math.min(level, chain.length - 1)] || null;
  }

  function draw() {
    frame = 0;
    if (!ui) return;
    const el = current();
    syncBar(el);
    if (!el || !el.isConnected) {
      ui.box.style.display = "none";
      ui.tag.style.display = "none";
      return;
    }
    const r = el.getBoundingClientRect();
    const s = ui.box.style;
    s.display = "block";
    s.left = r.left - 2 + "px";
    s.top = r.top - 2 + "px";
    s.width = r.width + 4 + "px";
    s.height = r.height + 4 + "px";
    if (!picking) {
      ui.tag.style.display = "none";
      return;
    }
    const text = (el.innerText || "").replace(/\s+/g, " ").trim();
    ui.tag.textContent = text ? (text.length > 60 ? text.slice(0, 59) + "…" : text) : "(no text here)";
    const t = ui.tag.style;
    t.display = "block";
    t.left = Math.max(4, Math.min(r.left - 2, window.innerWidth - 200)) + "px";
    t.top = (r.top >= 30 ? r.top - 28 : Math.min(r.bottom + 6, window.innerHeight - 26)) + "px";
    const z = zoomOf();
    if (z !== 1) {
      // A zoomed page: the label keeps its size on the screen, just above (or under) the outline.
      const vv = window.visualViewport;
      const above = r.top - 30 * z >= vv.offsetTop;
      Object.assign(t, { maxWidth: Math.round(vv.width * vv.scale * 0.8) + "px", transformOrigin: "0 0",
        left: Math.max(vv.offsetLeft + 4 * z, r.left - 2) + "px", top: (above ? r.top - 4 : r.bottom + 4) + "px",
        transform: above ? `scale(${z}) translateY(-100%)` : `scale(${z})` });
    } else if (t.transform) {
      Object.assign(t, { transform: "", transformOrigin: "", maxWidth: "min(420px,80vw)" });
    }
  }

  function redraw() {
    if (!frame) frame = requestAnimationFrame(draw);
  }

  function ours(e) {
    return !!ui && e.target === ui.host;
  }

  /** Outline `el` and its ancestors, from the innermost one. `y` is where the pointer, or the finger, is. */
  function pointAt(el, y) {
    chain = [];
    for (let n = el; n && n.nodeType === 1 && n !== document.body && n !== document.documentElement; n = n.parentElement) chain.push(n);
    level = 0;
    // Keep the hint out of the way of what is being pointed at.
    const z = zoomOf();
    const vv = window.visualViewport;
    const bottom = z !== 1 ? vv.offsetTop + vv.height : window.innerHeight;
    const low = y > bottom - (touch ? ui.hint.offsetHeight + 40 : 90) * z;
    ui.hint.style.bottom = low ? "auto" : "18px";
    ui.hint.style.top = low ? "18px" : "auto";
    hintTop = low;
    if (touch) fitPanels();
    redraw();
  }

  function onMove(e) {
    if (touch || ours(e) || !e.isTrusted) return;
    const el = e.target && e.target.nodeType === 1 ? e.target : null;
    if (!el || el === chain[0]) return;
    pointAt(el, e.clientY);
  }

  function swallow(e) {
    if (ours(e)) return;
    e.preventDefault();
    e.stopImmediatePropagation();
  }

  /** While picking by touch, touches reach no page script. They are not cancelled: the page still scrolls, a tap still clicks. */
  function hush(e) {
    if (!ours(e)) e.stopImmediatePropagation();
  }

  function onClick(e) {
    if (ours(e)) return;
    swallow(e);
    if (e.button !== 0 || !e.isTrusted) return; // a page script can not click for the user
    if (touch) {
      // A tap only outlines. The same tap again, or "Watch this", saves what is outlined.
      const el = e.target && e.target.nodeType === 1 ? e.target : null;
      if (el && el === chain[0]) choose();
      else if (el) pointAt(el, e.clientY);
      return;
    }
    if (!current()) onMove(e);
    choose();
  }

  function wider() {
    if (level < chain.length - 1) level++;
    redraw();
  }

  function narrower() {
    if (level > 0) level--;
    redraw();
  }

  function onKey(e) {
    if (!e.isTrusted) return;
    if (e.key === "Escape") {
      swallow(e);
      cancel();
    } else if (touch && ours(e)) {
      return; // a key on one of the touch buttons: the button answers it
    } else if (e.key === "ArrowUp") {
      swallow(e);
      wider();
    } else if (e.key === "ArrowDown") {
      swallow(e);
      narrower();
    } else if (e.key === "Enter" && current()) {
      swallow(e);
      choose();
    }
  }

  /** The touch buttons, under the hint: what the arrow keys, Enter and Esc do with a mouse and keyboard. */
  function touchBar() {
    bar = {
      wider: barButton("Wider", false, wider),
      narrower: barButton("Narrower", false, narrower),
      watch: barButton("Watch this", true, choose),
    };
    const row = make("div", "display:flex;flex-wrap:wrap;justify-content:center;gap:8px;margin-top:8px;pointer-events:auto;");
    row.append(bar.wider, bar.narrower, bar.watch, barButton("Cancel", false, cancel));
    return row;
  }

  /** A touch button: at least 40 px tall for a finger. A tap, or Enter or Space when it has the focus, runs it once. */
  function barButton(label, primary, onPress) {
    const b = make("button",
      "all:unset;box-sizing:border-box;display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:6px 14px;" +
      "border-radius:8px;cursor:pointer;font:600 13px/16px system-ui,sans-serif;" +
      (primary ? "background:" + ACCENT + ";color:#fff;" : "background:rgba(255,255,255,.14);color:#fff;"), label);
    b.type = "button";
    b.addEventListener("click", (e) => {
      if (e.isTrusted) onPress();
    });
    return b;
  }

  /** The touch buttons can only do what makes sense for what is outlined now. */
  function syncBar(el) {
    if (!bar) return;
    const set = (b, on) => {
      b.disabled = !on;
      b.style.opacity = on ? "1" : ".4";
    };
    set(bar.wider, level < chain.length - 1);
    set(bar.narrower, level > 0);
    set(bar.watch, !!el && el.isConnected);
  }

  function startPicking() {
    if (!ui) build();
    stopPicking(); // started again (from the popup, or "Pick another part"): afresh, for the screen there is now
    clearTimeout(closeTimer);
    ui.card.style.display = "none";
    touch = matchMedia(TOUCH).matches;
    if (touch) {
      ui.hint.replaceChildren(make("div", "", "Tap the part of the page to watch"), touchBar());
      ui.hint.style.pointerEvents = "auto"; // a tap on the hint is no tap on the page under it
    } else {
      ui.hint.textContent = "Click the part of the page to watch   ·   ↑ wider   ↓ narrower   ·   Esc to cancel";
      ui.hint.style.pointerEvents = "none"; // the pointer can point at what is under it
    }
    ui.hint.style.display = "block";
    hintTop = ui.hint.style.top === "18px";
    if (touch) fitPanels();
    ui.box.style.display = "none";
    ui.host.setAttribute(ATTR, "picking");
    chain = [];
    level = 0;
    syncBar(null);
    picking = true;
    // By touch there is no hovering: a tap outlines (onClick), and no stray mouse event may do it instead.
    if (!touch) window.addEventListener("mousemove", onMove, true);
    window.addEventListener("click", onClick, true);
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("scroll", redraw, true);
    window.addEventListener("resize", redraw, true);
    for (const type of BLOCKED) window.addEventListener(type, swallow, true);
    if (touch) for (const type of TOUCHES) window.addEventListener(type, hush, { capture: true, passive: true });
  }

  function stopPicking() {
    if (!picking) return;
    picking = false;
    bar = null;
    window.removeEventListener("mousemove", onMove, true);
    window.removeEventListener("click", onClick, true);
    window.removeEventListener("keydown", onKey, true);
    window.removeEventListener("scroll", redraw, true);
    window.removeEventListener("resize", redraw, true);
    for (const type of BLOCKED) window.removeEventListener(type, swallow, true);
    for (const type of TOUCHES) window.removeEventListener(type, hush, true);
    if (ui) {
      ui.hint.style.display = "none";
      ui.tag.style.display = "none";
    }
  }

  function cancel() {
    browser.runtime.sendMessage({ type: "pick:cancel" }).catch(() => {});
    teardown();
  }

  // ---------------------------------------------------------------- selectors

  function stableId(id) {
    if (!id || id.length > 60 || /\d{4,}|^\d|[:.]|^(ember|react|radix|headlessui|__)/i.test(id)) return false;
    try {
      return document.querySelectorAll("#" + CSS.escape(id)).length === 1;
    } catch {
      return false;
    }
  }

  /** Class names that look written by a person, not made up by a build tool or toggled by a script. */
  function stableClasses(el) {
    const out = [];
    for (const c of el.classList) {
      if (c.length < 2 || c.length > 40) continue;
      if (/\d{3,}|^_|^(css|sc|jsx|svelte|emotion)-|^(is|has|js)-/.test(c)) continue;
      if (/(^|-)(active|open|hover|focus|selected|visible|hidden|loaded|loading|current|show|hide)$/.test(c)) continue;
      out.push(c);
      if (out.length === 2) break;
    }
    return out;
  }

  function nth(el) {
    let n = 1;
    let more = false;
    for (let s = el.previousElementSibling; s; s = s.previousElementSibling) if (s.localName === el.localName) n++;
    for (let s = el.nextElementSibling; s && !more; s = s.nextElementSibling) if (s.localName === el.localName) more = true;
    return n > 1 || more ? ":nth-of-type(" + n + ")" : "";
  }

  function step(el, useClasses) {
    const tag = CSS.escape(el.localName);
    if (!useClasses) return tag + nth(el);
    const classes = stableClasses(el);
    if (!classes.length) return tag + nth(el);
    const sel = tag + classes.map((c) => "." + CSS.escape(c)).join("");
    let same = 0;
    for (const s of el.parentElement ? el.parentElement.children : []) if (s.matches(sel)) same++;
    return same > 1 ? sel + nth(el) : sel;
  }

  function path(el, useClasses, useIds) {
    const steps = [];
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (n === document.body) {
        steps.unshift("body");
        break;
      }
      if (n === document.documentElement) break;
      if (useIds && stableId(n.id)) {
        steps.unshift("#" + CSS.escape(n.id));
        break;
      }
      steps.unshift(step(n, useClasses));
    }
    return steps;
  }

  function unique(selector, el) {
    try {
      const found = document.querySelectorAll(selector);
      return found.length === 1 && found[0] === el;
    } catch {
      return false;
    }
  }

  /**
   * Several ways to find the same element again, most readable first. The
   * background tries each one on the HTML the server sends and keeps the one
   * whose text matches what was clicked.
   */
  function selectorsFor(el) {
    const out = [];
    const add = (s) => {
      if (s && !out.includes(s) && unique(s, el)) out.push(s);
    };
    if (stableId(el.id)) add("#" + CSS.escape(el.id));
    const named = path(el, true, true);
    for (let i = named.length - 1; i >= 0; i--) {
      const short = named.slice(i).join(" > ");
      if (unique(short, el)) {
        add(short);
        break;
      }
    }
    add(named.join(" > "));
    add(path(el, false, true).join(" > "));
    add(path(el, false, false).join(" > "));
    return out;
  }

  // --------------------------------------------------------------------- card

  function button(label, primary, onPress) {
    const b = make("button",
      "all:unset;box-sizing:border-box;padding:6px 12px;border-radius:7px;cursor:pointer;font:600 12.5px/16px system-ui,sans-serif;" +
      (primary ? "background:" + ACCENT + ";color:#fff;" : "background:rgba(255,255,255,.12);color:#fff;") +
      (matchMedia(TOUCH).matches ? "display:inline-flex;align-items:center;min-height:40px;" : ""), label); // big enough for a finger
    b.setAttribute("role", "button");
    b.tabIndex = 0;
    b.addEventListener("click", (e) => {
      if (e.isTrusted) onPress();
    });
    b.addEventListener("keydown", (e) => {
      if (e.isTrusted && (e.key === "Enter" || e.key === " ")) onPress();
    });
    return b;
  }

  /** Show a message card. `actions` is [[label, primary, handler]]; without actions it closes by itself. */
  function showCard(info, actions) {
    if (!ui) build();
    clearTimeout(closeTimer);
    const card = ui.card;
    card.replaceChildren();
    // The state (never the text) is mirrored on the host element.
    ui.host.setAttribute(ATTR, info.busy ? "busy" : info.code === "jsdrawn" ? "jsdrawn" : info.offerTab ? "offer" : info.ok ? "ok" : "problem");
    const mark = info.busy ? "" : info.ok ? "✓ " : "";
    card.append(make("div", "font-weight:700;font-size:14px;margin:0 0 4px;", mark + (info.title || "")));
    if (info.text) card.append(make("div", "color:#d6d6de;", info.text));
    if (info.sees) card.append(make("div", "margin-top:8px;padding:6px 8px;border-radius:6px;background:rgba(255,255,255,.08);color:#fff;overflow-wrap:anywhere;", "It sees: “" + info.sees + "”"));
    if (info.warn) card.append(make("div", "margin-top:8px;padding:6px 8px;border-radius:6px;background:rgba(245,158,11,.18);color:#fde7b0;", info.warn));
    if (actions && actions.length) {
      const row = make("div", "display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;");
      for (const [label, primary, onPress] of actions) row.append(button(label, primary, onPress));
      card.append(row);
    } else if (!info.busy) {
      const row = make("div", "display:flex;justify-content:flex-end;margin-top:10px;");
      row.append(button("OK", false, teardown));
      card.append(row);
      closeTimer = setTimeout(teardown, info.warn || !info.ok ? 14000 : 6000);
    }
    card.style.display = "block";
    fitPanels();
  }

  async function finish(request) {
    let res;
    try {
      res = await browser.runtime.sendMessage(request);
    } catch {
      res = null;
    }
    if (!res) res = { ok: false, title: "Heron did not answer", text: "Open Heron again and start over." };
    if (!ui) return; // closed meanwhile
    if (res.offerTab) {
      // A check in the background can not see this part. One in a real tab can: same part, read from this page now.
      const inTab = ["Watch it in a tab", true, () => {
        showCard({ busy: true, title: "Reading this part from the page…" });
        finish({ ...request, mode: "tab" });
      }];
      showCard(res, res.code !== "jsdrawn" ? [inTab, ["Cancel", false, cancel]] : [
        inTab,
        ["Pick another part", false, startPicking],
        ["Watch the whole page", false, () => {
          ui.box.style.display = "none";
          showCard({ busy: true, title: "Saving the page as it is now…" });
          finish({ type: "pick:whole" });
        }],
        ["Cancel", false, cancel],
      ]);
      return;
    }
    showCard(res);
    if (!res.ok) ui.box.style.display = "none";
  }

  function choose() {
    const el = current();
    if (!el) return;
    stopPicking();
    chain = [el];
    level = 0;
    draw();
    showCard({ busy: true, title: "Checking that Heron can see this part…", text: every ? "It will be checked every " + every + "." : "" });
    finish({ type: "pick:chosen", candidates: selectorsFor(el), text: (el.innerText || "").slice(0, 100000) });
  }

  // ----------------------------------------------------------------- messages

  browser.runtime.onMessage.addListener((msg) => {
    if (!msg || typeof msg.type !== "string") return undefined;
    if (msg.type === "heron:pick") {
      every = msg.every || "";
      startPicking();
      return Promise.resolve({ ok: true });
    }
    if (msg.type === "heron:toast") {
      if (!picking) showCard(msg);
      return Promise.resolve({ ok: true });
    }
    return undefined;
  });
})();
