// The readable text of a page: one line per block (paragraph, heading, list
// item, table row), so that a change in markup, in a script or in a tracking
// token never counts as a change.
//
// A classic script on purpose. The background and Heron's own pages load it
// through extract.js, and a check "in a tab" loads this same file into the
// open page, so both kinds of check read text by the same rules.
(() => {
  "use strict";
  if (globalThis.HeronText) return; // already loaded in this page

  const SKIP = new Set([
    "script", "style", "noscript", "template", "iframe", "frame", "object", "embed", "canvas", "svg", "math",
    "head", "audio", "video", "map", "select", "datalist", "link", "meta", "title",
  ]);
  const BLOCK = new Set([
    "address", "article", "aside", "blockquote", "body", "caption", "dd", "details", "dialog", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup",
    "hr", "html", "li", "main", "nav", "ol", "p", "pre", "section", "summary", "table", "tbody", "tfoot", "thead",
    "tr", "ul",
  ]);
  const CELL = "\u001f"; // marks the end of a table cell inside a row
  const SPACES = /[\s\u00a0\u1680\u2000-\u200d\u2028\u2029\u202f\u205f\u2060\u3000\ufeff]+/g;

  function squash(text) {
    return String(text || "").replace(SPACES, " ").trim();
  }

  function hiddenByMarkup(el) {
    if (el.hasAttribute("hidden")) return true;
    const style = el.getAttribute("style");
    return !!style && /(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)/i.test(style);
  }

  /**
   * Readable text of an element: one line per block, no empty lines.
   *
   * Without `live` the element belongs to a parsed copy of what a server sent:
   * nothing is laid out there, so blocks are told by their tag and only the
   * `hidden` attribute and inline styles can hide something.
   *
   * With `live` the element is in a page that is open in a tab. Then the page's
   * own styles decide: what it does not show is left out (display: none,
   * visibility: hidden, the inside of a closed <details>), what it lays out as
   * a block is a line of its own, and the inside of web components is read
   * where the page shows it (shadow roots, slots).
   */
  function textOf(root, live) {
    const out = [];
    let cur = "";
    const flush = () => {
      if (cur) {
        const line = cur.includes(CELL)
          ? cur.split(CELL).map(squash).filter(Boolean).join(" | ")
          : squash(cur);
        if (line) out.push(line);
        cur = "";
      }
    };
    const walk = (node, pre, shown) => {
      for (let c = node.firstChild; c; c = c.nextSibling) visit(c, pre, shown);
    };
    const visit = (c, pre, shown) => {
      if (c.nodeType === 3) {
        if (!shown) return;
        if (pre && c.nodeValue.includes("\n")) {
          const parts = c.nodeValue.split("\n");
          parts.forEach((part, i) => {
            if (i) flush();
            cur += part;
          });
        } else {
          cur += c.nodeValue;
        }
        return;
      }
      if (c.nodeType !== 1) return;
      const tag = c.localName;
      if (SKIP.has(tag)) return;
      let block = BLOCK.has(tag);
      let cell = tag === "td" || tag === "th";
      let keeps = pre || tag === "pre";
      let shows = true;
      if (live) {
        const style = getComputedStyle(c);
        const display = style.display;
        // No box at all: display: none, the inside of a closed <details>, or display: contents,
        // which only takes the element's own box away and still shows what is in it.
        if (!c.checkVisibility() && display !== "contents") return;
        shows = style.visibility === "visible";
        cell = display === "table-cell";
        block = !cell && display !== "contents" && !display.startsWith("inline") && !display.startsWith("ruby") && !display.startsWith("table-column");
        keeps = /^(?:pre|break-spaces)/.test(style.whiteSpace);
      } else if (hiddenByMarkup(c)) {
        return;
      }
      if (tag === "br") {
        flush();
        return;
      }
      if (block) flush();
      if (live && tag === "slot" && c.assignedNodes({ flatten: true }).length) {
        for (const given of c.assignedNodes({ flatten: true })) visit(given, keeps, shows);
      } else {
        const shadow = live ? c.openOrClosedShadowRoot || c.shadowRoot : null;
        walk(shadow || c, keeps, shows);
      }
      if (cell) cur += CELL;
      else if (block) flush();
    };
    if (root) {
      let shown = true;
      let inside = root;
      let keeps = root.localName === "pre";
      if (live && root.nodeType === 1) {
        const style = getComputedStyle(root);
        if (!root.checkVisibility() && style.display !== "contents") return "";
        shown = style.visibility === "visible";
        keeps = /^(?:pre|break-spaces)/.test(style.whiteSpace);
        inside = root.openOrClosedShadowRoot || root.shadowRoot || root;
      }
      walk(inside, keeps, shown);
    }
    flush();
    return out.join("\n");
  }

  globalThis.HeronText = { squash, textOf };
})();
