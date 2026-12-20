// Event page. Firefox stops it after about 30 seconds without work and starts
// it again for an alarm, a message or a permission change, so nothing that
// matters lives in a variable here: watches, saved versions, settings and a
// half-finished "add" are all in storage.local. The few module variables below
// only keep two things that happen at the same moment from tripping over each
// other.
//
// Jobs:
//   1. check watched pages on their schedule (one alarm, set to the next due watch),
//   2. compare what the server sent with the last saved version,
//   3. show changes on Heron's button (in the toolbar, or in Firefox's menu on
//      Android) and, if switched on, as a notification,
//   4. be the only writer of the watch list, so two pages can not overwrite each other.
//
// A check is a plain GET without cookies, straight from this browser to the
// watched site. A watch the user switched to "check in a tab" is read from a
// background tab instead, which Firefox loads like any page (scripts run, and
// the site gets the user's cookies). Nothing is sent anywhere else.

import { LIMITS, DEFAULT_SETTINGS, KEYS, ERRORS, WARNINGS, TAB_HELPS } from "./shared/config.js";
import { parseUrl, isWatchable, hostOf, originPattern, prettyUrl, clampInterval, intervalLabel, clip, uid } from "./shared/util.js";
import { squash, plainText, capText, kindOf, decodeBody, parseHtml, watchedText, coverage, similarity } from "./shared/extract.js";
import { summarize } from "./shared/diff.js";
import { normalizeCondition, conditionMet, firstNumber } from "./shared/condition.js";

const TICK = "heron-tick";
const EXT_ORIGIN = browser.runtime.getURL("");
const store = browser.storage.local;
const CHECK_ACCEPT = "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5";
const LOGIN = /(^|[./_-])(login|log-in|logon|signin|sign-in|sign_in|signon|auth|authorize|authenticate|oauth2?|sso|saml)([./_?-]|$)/i;
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

// ------------------------------------------------------------------- storage

let chain = Promise.resolve();
/** Run one read-change-write at a time. */
function locked(fn) {
  const run = chain.then(fn);
  chain = run.then(() => {}, () => {});
  return run;
}

async function getWatches() {
  const got = await store.get(KEYS.watches);
  return Array.isArray(got[KEYS.watches]) ? got[KEYS.watches] : [];
}

async function getSettings() {
  const got = await store.get(KEYS.settings);
  const s = { ...DEFAULT_SETTINGS, ...(got[KEYS.settings] || {}) };
  s.interval = clampInterval(s.interval);
  s.notify = !!s.notify;
  return s;
}

async function getSnap(id) {
  const key = KEYS.snap(id);
  const got = await store.get(key);
  const snap = got[key];
  return snap && Array.isArray(snap.versions) ? snap : { versions: [] };
}

/** Change the watch list under the lock, then refresh the badge and the alarm. */
function mutate(fn) {
  return locked(async () => {
    const list = await getWatches();
    const out = await fn(list);
    await store.set({ [KEYS.watches]: list });
    await afterChange(list);
    return out;
  });
}

function stripHash(raw) {
  const u = parseUrl(raw);
  if (!u) return String(raw || "");
  u.hash = "";
  return u.href;
}

// ----------------------------------------------------------- badge and alarm

function needsAttention(w) {
  return !w.paused && !!w.error && ((ERRORS[w.error.code] || {}).sticky || w.error.count >= 3);
}

async function updateBadge(list) {
  const unread = list.filter((w) => w.unread > 0).length;
  const trouble = list.filter(needsAttention).length;
  try {
    if (unread) {
      await browser.action.setBadgeBackgroundColor({ color: "#0b6bcb" });
      await browser.action.setBadgeTextColor({ color: "#ffffff" });
      await browser.action.setBadgeText({ text: String(unread) });
      await browser.action.setTitle({ title: `Heron: ${unread} watched page${unread === 1 ? "" : "s"} changed` });
    } else if (trouble) {
      await browser.action.setBadgeBackgroundColor({ color: "#b45309" });
      await browser.action.setBadgeTextColor({ color: "#ffffff" });
      await browser.action.setBadgeText({ text: "!" });
      await browser.action.setTitle({ title: `Heron: ${trouble} watch${trouble === 1 ? " needs" : "es need"} a look` });
    } else {
      await browser.action.setBadgeText({ text: "" });
      await browser.action.setTitle({ title: null });
    }
  } catch {
    // The badge is a nicety; a check must never fail because of it.
  }
}

let running = null; // the check run in progress, if any
const busy = new Map(); // watch id -> the check of that watch that is under way

async function schedule(list) {
  if (running) return; // the run sets the alarm itself when it is done
  const active = (list || (await getWatches())).filter((w) => !w.paused);
  if (!active.length) {
    await browser.alarms.clear(TICK);
    return;
  }
  // A watch that is being checked right now gets its next time from that check. Until then it only
  // needs a far heartbeat, in case Firefox stops this page before the check is done.
  const now = Date.now();
  const next = Math.min(...active.map((w) => (busy.has(w.id) ? Math.max(w.nextCheck || 0, now + 30000) : w.nextCheck || 0)));
  await browser.alarms.create(TICK, { when: Math.max(now + 1000, next) });
}

async function afterChange(list) {
  await updateBadge(list);
  await schedule(list);
}

// -------------------------------------------------------------- fetch a page

function statusCode(status) {
  if (status === 404 || status === 410) return "notfound";
  if ([401, 403, 407, 429, 451].includes(status)) return "blocked";
  if (status >= 500) return "server";
  return "http";
}

function looksLikeLogin(orig, final) {
  const o = parseUrl(orig);
  const f = parseUrl(final);
  if (!o || !f) return false;
  const where = (u) => u.hostname + u.pathname;
  return LOGIN.test(where(f)) && !LOGIN.test(where(o));
}

/** The body as bytes, or null when it is larger than `max`. */
async function readCapped(res, max) {
  if (Number(res.headers.get("content-length")) > max) {
    if (res.body) res.body.cancel().catch(() => {});
    return null;
  }
  if (!res.body) {
    const all = new Uint8Array(await res.arrayBuffer());
    return all.length > max ? null : all;
  }
  const reader = res.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > max) {
      reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
  const out = new Uint8Array(size);
  let at = 0;
  for (const c of chunks) {
    out.set(c, at);
    at += c.length;
  }
  return out;
}

/**
 * Get a page the way every check does: one GET, no cookies, no referrer, no cache.
 * Returns { ok: true, kind: "html", doc } or { ok: true, kind: "text", raw },
 * or { ok: false, code, detail }.
 */
async function loadPage(url) {
  let allowed = false;
  try {
    allowed = await browser.permissions.contains({ origins: [originPattern(url)] });
  } catch {
    allowed = false;
  }
  if (!allowed) return { ok: false, code: "permission" };
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), LIMITS.fetchTimeoutMs);
  try {
    const res = await fetch(url, {
      method: "GET",
      redirect: "follow",
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
      signal: ctrl.signal,
      headers: { Accept: CHECK_ACCEPT },
    });
    if (res.status >= 400 || res.status === 0) {
      if (res.body) res.body.cancel().catch(() => {});
      return { ok: false, code: statusCode(res.status), detail: "HTTP " + res.status };
    }
    if (res.redirected && looksLikeLogin(url, res.url)) {
      if (res.body) res.body.cancel().catch(() => {});
      return { ok: false, code: "login", detail: prettyUrl(res.url) };
    }
    const type = res.headers.get("content-type") || "";
    const kind = kindOf(type);
    if (kind === "other") {
      if (res.body) res.body.cancel().catch(() => {});
      return { ok: false, code: "type", detail: type.split(";")[0] };
    }
    const bytes = await readCapped(res, LIMITS.bodyBytes);
    if (!bytes) return { ok: false, code: "toobig" };
    const raw = decodeBody(bytes, type);
    return kind === "html" ? { ok: true, kind, doc: parseHtml(raw) } : { ok: true, kind, raw };
  } catch (e) {
    if (ctrl.signal.aborted) return { ok: false, code: "timeout" };
    return { ok: false, code: "network", detail: String((e && e.message) || e) };
  } finally {
    clearTimeout(timer);
  }
}

/** The watched text of a loaded page: { ok: true, text, truncated } or { ok: false, code }. */
function readWatched(page, selector) {
  if (!page.ok) return page;
  let got;
  if (page.kind === "html") {
    got = watchedText(page.doc, selector);
    if (!got.ok) return got;
  } else {
    if (selector) return { ok: false, code: "missing" };
    got = { text: plainText(page.raw) };
  }
  const capped = capText(got.text, LIMITS.snapshotChars);
  return { ok: true, text: capped.text, truncated: capped.truncated };
}

// ------------------------------------------------------------ check in a tab

let tabLane = Promise.resolve();
/** One check tab at a time. */
function oneTab(fn) {
  const run = tabLane.then(fn, fn);
  tabLane = run.then(() => {}, () => {});
  return run;
}

/**
 * Runs inside the tab, after shared/text.js: what the page shows right now.
 * Firefox injects it as source text, so it can use nothing else from this file.
 */
function readLivePage(selector, max) {
  const nav = performance.getEntriesByType("navigation")[0];
  const out = {
    url: location.href,
    status: (nav && nav.responseStatus) || 0,
    type: document.contentType || "",
    ready: document.readyState,
    fetched: performance.getEntriesByType("resource").length, // grows while the page is still fetching things
  };
  let root = document.body || document.documentElement;
  if (selector) {
    try {
      root = document.querySelector(selector);
    } catch {
      return { ...out, code: "selector" };
    }
    if (!root) return { ...out, code: "missing" };
  }
  const text = globalThis.HeronText.textOf(root, true);
  return { ...out, text: text.slice(0, max), long: text.length > max };
}

/** One look at a tab: the reading, or null while Firefox does not let Heron into it. */
async function readTab(tabId, selector) {
  try {
    await browser.scripting.executeScript({ target: { tabId }, files: ["shared/text.js"], injectImmediately: true });
    const [r] = await browser.scripting.executeScript({
      target: { tabId },
      func: readLivePage,
      args: [selector || "", LIMITS.snapshotChars * 2],
      injectImmediately: true,
    });
    return r && r.result && typeof r.result === "object" ? r.result : null;
  } catch {
    return null;
  }
}

/** A reading as the outcome of a check: { ok: true, text, truncated } or { ok: false, code, detail }. */
function fromReading(r, url) {
  if (r.status >= 400) return { ok: false, code: statusCode(r.status), detail: "HTTP " + r.status };
  if (looksLikeLogin(url, r.url)) return { ok: false, code: "signin", detail: prettyUrl(r.url) };
  if (kindOf(r.type) === "other") return { ok: false, code: "type", detail: r.type };
  if (r.code) return { ok: false, code: r.code };
  const capped = capText(r.text, LIMITS.snapshotChars);
  return { ok: true, text: capped.text, truncated: capped.truncated || !!r.long };
}

/**
 * Is this address a page at all? Asked once, without cookies, before a tab is
 * opened for a watch the first time: an address that is a download would be
 * downloaded again at every check.
 */
async function isPage(url) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), LIMITS.fetchTimeoutMs);
  try {
    const res = await fetch(url, {
      method: "GET",
      redirect: "follow",
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
      signal: ctrl.signal,
      headers: { Accept: CHECK_ACCEPT },
    });
    const type = res.headers.get("content-type") || "";
    const download = /^\s*attachment/i.test(res.headers.get("content-disposition") || "");
    if (res.body) res.body.cancel().catch(() => {});
    if (res.ok && (download || kindOf(type) === "other")) return { ok: false, code: "type", detail: type.split(";")[0] };
    return { ok: true };
  } catch {
    return { ok: true }; // could not tell from here; the tab will
  } finally {
    clearTimeout(timer);
  }
}

/**
 * A normal window for the check tab: one the user is not looking at, if there is one.
 * Firefox for Android has no windows: there the answer is { id: null } and the tab goes in its one tab list.
 */
async function windowForTab() {
  if (!browser.windows) return { id: null };
  let all = [];
  try {
    all = await browser.windows.getAll({ windowTypes: ["normal"] });
  } catch {
    return null;
  }
  all = all.filter((w) => !w.incognito);
  return all.find((w) => w.state === "minimized") || all.find((w) => !w.focused) || all[0] || null;
}

/** Wait for a check tab to load and for its text to settle. */
async function watchTab(tabId, url, selector, known) {
  const start = Date.now();
  let blockedSince = 0; // since when the tab has finished loading and still can not be read
  let loadedAt = 0;
  let lastKey = null;
  let sameSince = 0;
  for (;;) {
    await sleep(LIMITS.tabPollMs);
    let info;
    try {
      info = await browser.tabs.get(tabId);
    } catch {
      return { ok: false, code: "postponed" }; // the user closed it
    }
    const now = Date.now();
    const r = await readTab(tabId, selector);
    if (!r) {
      // Not readable: still on its way, on another site, a download, or one of Firefox's own error pages.
      if (info.status === "complete") {
        blockedSince = blockedSince || now;
        if (now - blockedSince >= LIMITS.tabBlockedMs) {
          return info.url && originPattern(info.url) === originPattern(url) ? { ok: false, code: "network" } : { ok: false, code: "offsite" };
        }
      } else {
        blockedSince = 0;
      }
      if (now - start > LIMITS.tabLoadMs) return { ok: false, code: "timeout" };
      lastKey = null;
      continue;
    }
    blockedSince = 0;
    if (r.ready !== "complete" && now - start <= LIMITS.tabLoadMs) continue; // still loading
    loadedAt = loadedAt || now;
    const res = fromReading(r, url);
    if (!res.ok && res.code !== "missing") return res; // an error page, a sign-in page: waiting changes nothing
    const first = known == null;
    const asSaved = res.ok && !first && res.text === known;
    // What has to hold still: the text, and for a first reading also the number of things the page has fetched.
    const key = (res.ok ? "=" + res.text : "!" + res.code) + (first ? "#" + r.fetched : "");
    if (key !== lastKey) {
      lastKey = key;
      sameSince = now;
    }
    if (now - loadedAt >= LIMITS.tabSettleMs) return res;
    // The saved text, or a first reading (nothing to compare it with), is taken once the page has shown it
    // for a moment without changing it. Not at once: a page may show what it showed last time and fetch the
    // news a moment later, and that must not pass as "no change".
    if (now - sameSince >= LIMITS.tabQuietMs && (asSaved || (first && res.ok && res.text))) return res;
    // Any other reading differs from what is saved and gets the whole time to settle. A page often shows a
    // frame first and fills it in later, and a part can be missing or say "Loading" until then: that must
    // not be taken for a change.
  }
}

/**
 * Read a page the way the user sees it: open it in a background tab, wait until
 * it has drawn itself, read the text and close the tab again. `known` is the
 * saved text, if there is one: a tab that keeps showing exactly that for a
 * moment is done; a tab that shows something else is given time to settle.
 * Returns { ok: true, text, truncated } or { ok: false, code, detail }.
 */
async function renderPage(url, selector, known) {
  let allowed = false;
  try {
    allowed = await browser.permissions.contains({ origins: [originPattern(url)] });
  } catch {
    allowed = false;
  }
  if (!allowed) return { ok: false, code: "permission" };
  if (known == null) {
    const page = await isPage(url);
    if (!page.ok) return page;
  }
  return oneTab(async () => {
    const win = await windowForTab();
    if (!win) return { ok: false, code: "postponed" }; // no window to open a tab in: later
    const props = { url, active: false };
    if (win.id == null) {
      // Firefox for Android puts a new tab next to the one in front. With a private tab there, and Heron allowed
      // in private tabs, it would open privately: put the check off before opening anything.
      const [front] = await browser.tabs.query({ active: true }).catch(() => []);
      if (front && front.incognito) return { ok: false, code: "private" };
    } else {
      // A computer: muted, in a window the user is not looking at. Firefox for Android has no windows and
      // refuses the whole call when it is asked to mute.
      props.muted = true;
      props.windowId = win.id;
    }
    let tab;
    try {
      tab = await browser.tabs.create(props);
    } catch (e) {
      // Firefox for Android refuses the tab while it shows a private tab and Heron is not allowed in private ones.
      if (win.id == null) return { ok: false, code: "private" };
      return { ok: false, code: "network", detail: String((e && e.message) || e) };
    }
    if (tab.incognito) {
      // Firefox for Android opens it as a private tab while it shows one (if Heron is allowed there). A private
      // tab has none of the user's sign-ins, so it would read the page wrongly: put the check off instead.
      await browser.tabs.remove(tab.id).catch(() => {});
      return { ok: false, code: "private" };
    }
    await browser.storage.session.set({ [KEYS.checkTab]: tab.id }).catch(() => {});
    try {
      return await watchTab(tab.id, url, selector, known);
    } finally {
      await browser.tabs.remove(tab.id).catch(() => {});
      await browser.storage.session.remove(KEYS.checkTab).catch(() => {});
    }
  });
}

/** A check tab left open by a background page that Firefox stopped halfway is closed when the page starts again. */
async function closeLeftoverTab() {
  try {
    const got = await browser.storage.session.get(KEYS.checkTab);
    if (!Number.isInteger(got[KEYS.checkTab])) return;
    await browser.storage.session.remove(KEYS.checkTab);
    await browser.tabs.remove(got[KEYS.checkTab]);
  } catch {
    // Already closed.
  }
}

// ------------------------------------------------------------------- checking

function trimHistory(snap) {
  const v = snap.versions;
  while (v.length > LIMITS.versions) v.shift();
  const total = () => v.reduce((n, x) => n + x.text.length, 0);
  while (v.length > 2 && total() > LIMITS.historyChars) v.shift();
}

/** What to tell the user about a fresh baseline, or null. `seen` is the text the user had on screen. */
function warningFor(text, seen, selector, scripts) {
  if (selector) {
    if (seen != null && squash(seen) !== squash(text) && similarity(seen, text) < 0.5) return { code: "differs" };
    return null;
  }
  if (seen != null && squash(seen).length > 200) {
    const share = coverage(seen, text);
    if (share < 0.5) return { code: "partial", pct: Math.round(share * 100) };
  }
  if (text.length < 150 && scripts > 0) return { code: "thin" }; // next to nothing to read, and scripts to draw the rest
  return null;
}

/**
 * Check one watch now. `page` is an already loaded copy (used right after the
 * user picked a part: the fetched page, or for a watch that is checked in a
 * tab the reading of the user's own tab), `seen` the text the user had on
 * screen when adding.
 * Resolves to { id, name, url, changed, quiet, baseline, postponed, error, sample, now }
 * or null when the watch is gone or was edited meanwhile. `changed` is a change
 * the user is told about; `quiet` one that was saved but did not meet the
 * watch's condition. With `join: false` (a scheduled run) the answer is null
 * when the watch is being checked already.
 */
function checkWatch(id, opts = {}) {
  const under = busy.get(id);
  if (under) {
    // This watch is being checked right now, and one check at a time is enough: a check in a tab takes
    // seconds, and a second tab for the same page would only be in the way. A scheduled run leaves the
    // watch to the check that is under way. Anyone else waits for that check and takes its answer; if
    // the watch was edited meanwhile that check counts for nothing, and a new one is made.
    if (opts.join === false) return Promise.resolve(null);
    const again = () => checkWatch(id, opts);
    return under.then((r) => r || again(), again);
  }
  const run = checkOnce(id, opts).finally(() => {
    if (busy.get(id) === run) busy.delete(id);
  });
  busy.set(id, run);
  return run;
}

async function checkOnce(id, { page = null, seen = null } = {}) {
  const before = (await getWatches()).find((w) => w.id === id);
  if (!before) return null;
  const inTab = before.mode === "tab";
  let res;
  let scripts = 0;
  if (inTab && page) {
    res = page;
  } else if (inTab) {
    const saved = (await getSnap(id)).versions;
    res = await renderPage(before.url, before.selector, saved.length ? saved[saved.length - 1].text : null);
  } else {
    const loaded = page || (await loadPage(before.url));
    res = readWatched(loaded, before.selector);
    scripts = loaded.ok && loaded.kind === "html" ? loaded.doc.scripts.length : 0;
  }
  return locked(async () => {
    const list = await getWatches();
    const w = list.find((x) => x.id === id);
    if (!w || w.url !== before.url || w.selector !== before.selector || (w.mode || "") !== (before.mode || "")) return null;
    const now = Date.now();
    const every = clampInterval(w.interval) * 60000;
    const out = { id, name: w.name, url: w.url, changed: false, quiet: false, baseline: false, postponed: false, error: null, sample: "", now: "" };
    if (!res.ok) {
      const offline = navigator.onLine === false && (res.code === "network" || res.code === "timeout");
      const putOff = res.code === "postponed" || res.code === "private";
      if (offline || putOff) {
        // Nothing wrong with the watch: no connection, or no tab could be opened or kept open for it.
        w.nextCheck = now + Math.min(every, LIMITS.retryMinutes * 60000);
        out.postponed = putOff;
        if (putOff) {
          // A check in a tab may wait a while, but not for ever without a word: after a day its row says why.
          w.putOff = w.putOff || now;
          if (now - w.putOff > LIMITS.putOffMs) {
            const prev = w.error;
            const same = prev && prev.code === res.code;
            w.error = { code: res.code, detail: "", since: w.putOff, count: same ? prev.count + 1 : 1 };
          }
        }
      } else {
        const prev = w.error;
        const same = prev && prev.code === res.code;
        w.error = { code: res.code, detail: clip(res.detail || "", 200), since: same ? prev.since : now, count: same ? prev.count + 1 : 1 };
        w.lastCheck = now;
        w.putOff = 0;
        const soon = (res.code === "network" || res.code === "timeout") && w.error.count <= 3;
        w.nextCheck = now + (soon ? Math.min(every, LIMITS.retryMinutes * 60000) : every);
        out.error = res.code;
      }
    } else {
      const key = KEYS.snap(id);
      const snap = await getSnap(id);
      const latest = snap.versions[snap.versions.length - 1];
      w.error = null;
      w.putOff = 0;
      w.lastCheck = now;
      w.nextCheck = now + every;
      w.size = res.text.length;
      w.truncated = !!res.truncated;
      if (!latest) {
        snap.versions.push({ at: now, text: res.text });
        w.warn = inTab ? null : warningFor(res.text, seen, w.selector, scripts);
        out.baseline = true;
        out.sample = clip(res.text, 140);
        await store.set({ [key]: snap });
      } else if (latest.text !== res.text) {
        const sum = summarize(latest.text, res.text);
        snap.versions.push({ at: now, text: res.text });
        trimHistory(snap);
        w.lastChange = now;
        w.changes = (w.changes || 0) + 1;
        w.delta = { added: sum.added, removed: sum.removed, sample: sum.sample };
        await store.set({ [key]: snap });
        const cond = normalizeCondition(w.cond);
        if (conditionMet(cond, res.text)) {
          w.unread = (w.unread || 0) + 1;
          out.changed = true;
          out.sample = sum.sample;
          if (cond && (cond.kind === "below" || cond.kind === "above")) out.now = (firstNumber(res.text) || { raw: "" }).raw;
          const got = await store.get(KEYS.stats);
          const stats = got[KEYS.stats] || {};
          await store.set({ [KEYS.stats]: { ...stats, changes: (stats.changes || 0) + 1 } });
        } else {
          // Saved like every change, but not the news this watch waits for: no number on the button, no notification.
          w.held = (w.held || 0) + 1;
          out.quiet = true;
        }
      }
    }
    await store.set({ [KEYS.watches]: list });
    await afterChange(list);
    return out;
  });
}

/** Check several watches: sites side by side, but one request at a time per site with a pause in between. */
async function checkMany(ids) {
  const list = await getWatches();
  const lanes = new Map();
  for (const id of ids) {
    const w = list.find((x) => x.id === id);
    if (!w) continue;
    const host = hostOf(w.url);
    if (!lanes.has(host)) lanes.set(host, []);
    lanes.get(host).push(id);
  }
  const queue = [...lanes.values()];
  const results = [];
  const worker = async () => {
    for (let lane = queue.shift(); lane; lane = queue.shift()) {
      for (let i = 0; i < lane.length; i++) {
        if (i) await sleep(LIMITS.hostGapMs);
        try {
          const r = await checkWatch(lane[i], { join: false });
          if (r) results.push(r);
        } catch {
          // One broken watch must not stop the others.
        }
      }
    }
  };
  await Promise.all(Array.from({ length: LIMITS.parallelHosts }, worker));
  return results;
}

/** Check every watch that is due, then set the alarm for the next one. */
function runDue() {
  if (running) return running;
  running = (async () => {
    // If Firefox stops this page halfway, this alarm brings it back to finish.
    await browser.alarms.create(TICK, { when: Date.now() + 2 * 60000 });
    if (navigator.onLine === false) return [];
    const now = Date.now();
    const due = (await getWatches()).filter((w) => !w.paused && (w.nextCheck || 0) <= now + 2000);
    const results = due.length ? await checkMany(due.map((w) => w.id)) : [];
    await notify(results);
    return results;
  })().catch(() => []).finally(async () => {
    running = null;
    if (navigator.onLine === false) await browser.alarms.create(TICK, { when: Date.now() + 5 * 60000 });
    else await schedule().catch(() => {});
  });
  return running;
}

// -------------------------------------------------------------- notifications

async function notify(results) {
  const changed = results.filter((r) => r && r.changed);
  if (!changed.length || !browser.notifications) return;
  if (!(await getSettings()).notify) return;
  const iconUrl = browser.runtime.getURL("icons/icon-96.png");
  try {
    if (changed.length <= 3) {
      for (const r of changed) {
        await browser.notifications.create(`change:${r.id}:${Date.now()}`, {
          type: "basic",
          iconUrl,
          title: "Changed: " + r.name,
          // The number the condition looked at, unless the changed line shows it anyway.
          message: (r.now && !(r.sample || "").includes(r.now) ? "Now " + r.now + ". " : "") + (r.sample || prettyUrl(r.url)),
        });
      }
    } else {
      await browser.notifications.create(`changes:${Date.now()}`, {
        type: "basic",
        iconUrl,
        title: `${changed.length} watched pages changed`,
        message: clip(changed.map((r) => r.name).join(", "), 200),
      });
    }
  } catch {
    // Notifications switched off in the system: the badge still shows the change.
  }
}

function onNotificationClicked(nid) {
  const m = /^change:([0-9a-f]+):/.exec(nid);
  const url = m ? "changes/changes.html?id=" + m[1] : "app/app.html";
  // Firefox for Android refuses it while it shows a private tab and Heron is not allowed in private ones.
  browser.tabs.create({ url: browser.runtime.getURL(url) }).catch(() => {});
  browser.notifications.clear(nid);
}

let notifyWired = false;
function wireNotifications() {
  if (notifyWired || !browser.notifications) return;
  browser.notifications.onClicked.addListener(onNotificationClicked);
  notifyWired = true;
}

// --------------------------------------------------------------- add a watch

/** Words for the page toast, the picker and the popup after an add. */
function describe(res, what) {
  if (!res.ok) {
    if (res.code === "exists") return { ok: false, code: "exists", id: res.id, title: "Already watching this", text: "Heron already has a watch for exactly this." };
    if (res.code === "full") return { ok: false, code: "full", title: "Watch list is full", text: `Heron keeps up to ${LIMITS.watches} watches. Delete one to add another.` };
    if (res.code === "bad-url") return { ok: false, code: "bad-url", title: "Can't watch this address", text: "Heron can watch http and https pages." };
    return { ok: false, code: res.code || "error", title: "Could not add the watch", text: (ERRORS[res.code] || {}).text || "Something went wrong." };
  }
  const w = res.watch;
  const how = w.mode === "tab"
    ? `Every ${intervalLabel(w.interval)} it opens the page in a background tab for a moment and reads it there.`
    : `It checks every ${intervalLabel(w.interval)}, on this device.`;
  const out = { ok: true, id: w.id, title: `Heron is watching ${what}`, text: how, warn: "", sees: "" };
  if (w.error) {
    out.level = "warn";
    out.warn = `The first check did not work: ${(ERRORS[w.error.code] || {}).text || w.error.code} `
      + (w.mode !== "tab" && TAB_HELPS.errors.includes(w.error.code)
        ? "To watch it anyway, choose “Check in a tab instead” for this watch in Heron's list."
        : "Heron will keep trying.");
  } else {
    if (w.selector && res.sample) out.sees = clip(res.sample, 110);
    if (w.warn) {
      out.level = "warn";
      out.warn = WARNINGS[w.warn.code] || "";
    } else if (w.truncated) {
      out.level = "warn";
      out.warn = WARNINGS.truncated;
    }
  }
  return out;
}

/**
 * Create a watch and save its first version.
 * `spec` is { url, name, selector, interval, paused, mode, cond }.
 */
async function addWatch(spec, { page = null, seen = null, check = true } = {}) {
  const url = String(spec.url || "").trim();
  if (!isWatchable(url) || url.length > LIMITS.urlChars) return { ok: false, code: "bad-url" };
  const selector = String(spec.selector || "").trim().slice(0, LIMITS.selectorChars);
  const settings = await getSettings();
  const now = Date.now();
  const watch = {
    id: uid(),
    name: clip(spec.name, LIMITS.nameChars) || prettyUrl(url),
    url,
    selector,
    interval: clampInterval(spec.interval == null ? settings.interval : spec.interval),
    paused: !!spec.paused,
    mode: spec.mode === "tab" ? "tab" : "", // "tab": checked in a real tab
    cond: normalizeCondition(spec.cond), // only changes that meet it are news
    held: 0, // changes since the user last looked that did not meet it
    createdAt: now,
    lastCheck: 0,
    lastChange: 0,
    nextCheck: now,
    putOff: 0, // since when every check in a tab has been put off; 0 while they are not
    unread: 0,
    changes: 0,
    size: 0,
    truncated: false,
    error: null,
    warn: null,
    delta: null,
  };
  const added = await mutate((list) => {
    if (list.length >= LIMITS.watches) return { ok: false, code: "full" };
    const dup = list.find((w) => w.url === url && w.selector === selector);
    if (dup) return { ok: false, code: "exists", id: dup.id };
    list.push(watch);
    return { ok: true };
  });
  if (!added.ok) return added;
  let first = null;
  if (check) first = await checkWatch(watch.id, { page, seen });
  const fresh = (await getWatches()).find((w) => w.id === watch.id) || watch;
  return { ok: true, id: watch.id, watch: fresh, sample: first ? first.sample : "" };
}

function popupOpen() {
  try {
    return browser.extension.getViews({ type: "popup" }).length > 0;
  } catch {
    return false;
  }
}

/** Load the in-page script into a tab and hand it a message. */
async function tellPage(tabId, message) {
  try {
    await browser.scripting.executeScript({ target: { tabId }, files: ["content/picker.js"] });
    const res = await browser.tabs.sendMessage(tabId, message, { frameId: 0 });
    return res || { ok: true };
  } catch (e) {
    // about: pages, addons.mozilla.org, the PDF viewer: Firefox lets no add-on in there.
    return { ok: false, code: "blocked", detail: String((e && e.message) || e) };
  }
}

/** What the user has on screen in a tab, to compare with what the server sends. */
async function textOnScreen(tabId, url) {
  try {
    const tab = await browser.tabs.get(tabId);
    if (!tab.url || stripHash(tab.url) !== stripHash(url)) return null;
    const [r] = await browser.scripting.executeScript({
      target: { tabId },
      func: () => (document.body ? document.body.innerText.slice(0, 200000) : ""),
    });
    return r && typeof r.result === "string" ? r.result : null;
  } catch {
    return null;
  }
}

async function getPending() {
  const got = await store.get(KEYS.pending);
  const p = got[KEYS.pending];
  if (!p) return null;
  if (Date.now() - p.at > LIMITS.pendingMs) {
    await store.remove(KEYS.pending);
    return null;
  }
  return p;
}

/**
 * The popup asked to watch the page in a tab. The site permission may still be
 * waiting for the user's answer (Firefox closes the popup while it asks), so
 * the request is parked in storage and finished from permissions.onAdded.
 */
async function beginAdd(msg) {
  const url = stripHash(msg.url);
  if (!isWatchable(url)) return describe({ ok: false, code: "bad-url" });
  if (!Number.isInteger(msg.tabId)) return { ok: false, code: "no-tab" };
  await locked(() => store.set({
    [KEYS.pending]: {
      mode: msg.mode === "part" ? "part" : "page",
      stage: "permission",
      tabId: msg.tabId,
      url,
      title: clip(msg.title, LIMITS.nameChars),
      interval: clampInterval(msg.interval),
      origin: originPattern(url),
      at: Date.now(),
    },
  }));
  return completePending();
}

async function completePending() {
  const p = await locked(async () => {
    const pending = await getPending();
    if (!pending || pending.stage !== "permission") return null;
    if (!(await browser.permissions.contains({ origins: [pending.origin] }))) return null;
    if (pending.mode === "page") await store.remove(KEYS.pending);
    else await store.set({ [KEYS.pending]: { ...pending, stage: "picking" } });
    return pending;
  });
  if (!p) return { ok: true, waiting: true };
  if (p.mode === "part") {
    const res = await tellPage(p.tabId, { type: "heron:pick", every: intervalLabel(p.interval) });
    if (!res.ok) {
      await store.remove(KEYS.pending);
      return lastAdd(p, { ok: false, code: "blocked", title: "Can't pick on this page", text: "Firefox doesn't let add-ons work on this page." });
    }
    return { ok: true, picking: true };
  }
  const seen = await textOnScreen(p.tabId, p.url);
  const res = describe(await addWatch({ url: p.url, name: p.title, selector: "", interval: p.interval }, { seen }), "this page");
  await lastAdd(p, res);
  if (!popupOpen()) await tellPage(p.tabId, { type: "heron:toast", ...res });
  return res;
}

/** Leave the outcome where the popup can find it: it may have been closed and reopened meanwhile. */
async function lastAdd(p, res) {
  await store.set({ [KEYS.lastAdd]: { ...res, at: Date.now(), tabId: p.tabId, url: p.url } });
  return res;
}

async function permissionAnswer(msg) {
  if (msg.granted) return completePending();
  await locked(async () => {
    const pending = await getPending();
    if (pending && pending.stage === "permission") await store.remove(KEYS.pending);
  });
  return { ok: true };
}

/** The pending "watch one part" that a message from a page belongs to, or null. */
async function pickingFor(sender) {
  const p = await getPending();
  if (!p || p.stage !== "picking" || !sender.tab || sender.tab.id !== p.tabId || sender.frameId !== 0) return null;
  const url = stripHash(sender.url || "");
  if (!isWatchable(url) || originPattern(url) !== p.origin) return null;
  return { ...p, url };
}

/**
 * The user clicked a part of the page. Load the page the way a check does and
 * see whether that part is in it: parts drawn later by JavaScript are not.
 */
async function pickChosen(msg, sender) {
  const p = await pickingFor(sender);
  if (!p) return { ok: false, code: "stale", title: "Picking timed out", text: "Open Heron again and start over." };
  const candidates = (Array.isArray(msg.candidates) ? msg.candidates : [])
    .filter((s) => typeof s === "string" && s && s.length <= LIMITS.selectorChars)
    .slice(0, 6);
  if (msg.mode === "tab") return pickInTab(p, candidates, sender);
  const page = await loadPage(p.url);
  if (!page.ok) {
    if (!TAB_HELPS.errors.includes(page.code)) return describe(page);
    return {
      ok: false,
      code: page.code,
      offerTab: true,
      title: "Heron can't read this page in the background",
      text: (ERRORS[page.code] || {}).text + " It can still watch this part by opening the page in a background tab at every check, signed in the way you are.",
    };
  }
  const seen = squash(msg.text);
  let best = null;
  if (page.kind === "html") {
    for (const selector of candidates) {
      const got = watchedText(page.doc, selector);
      if (!got.ok) continue;
      const score = squash(got.text) === seen ? 2 : similarity(got.text, seen);
      if (!best || score > best.score) best = { selector, text: got.text, score };
      if (score === 2) break;
    }
  }
  if (!best || (!squash(best.text) && seen)) {
    return {
      ok: false,
      code: "jsdrawn",
      offerTab: true,
      title: "Heron can't see this part in the background",
      text: "It is not in the HTML the server sends: the page draws it later with JavaScript. Heron can still watch it by opening the page in a background tab at every check.",
    };
  }
  const res = await addWatch({ url: p.url, name: p.title, selector: best.selector, interval: p.interval }, { page, seen: msg.text });
  if (res.ok || res.code === "exists") await store.remove(KEYS.pending);
  return describe(res, "this part");
}

/**
 * "Watch it in a tab": the part is read from the user's own tab right now, and
 * from a background tab at every check after that.
 */
async function pickInTab(p, candidates, sender) {
  const selector = candidates[0];
  if (!selector) return { ok: false, code: "selector", title: "Heron can't point at this part", text: "Pick a larger part around it, or watch the whole page." };
  const r = await readTab(sender.tab.id, selector);
  const page = r ? fromReading(r, p.url) : { ok: false, code: "missing" };
  if (!page.ok) return describe(page);
  const res = await addWatch({ url: p.url, name: p.title, selector, interval: p.interval, mode: "tab" }, { page });
  if (res.ok || res.code === "exists") await store.remove(KEYS.pending);
  return describe(res, "this part");
}

async function pickWhole(sender) {
  const p = await pickingFor(sender);
  if (!p) return { ok: false, code: "stale", title: "Picking timed out", text: "Open Heron again and start over." };
  await store.remove(KEYS.pending);
  const seen = await textOnScreen(p.tabId, p.url);
  return describe(await addWatch({ url: p.url, name: p.title, selector: "", interval: p.interval }, { seen }), "this page");
}

// ------------------------------------------------------------- list actions

async function updateWatch(id, patch) {
  let reset = false;
  let oldOrigin = "";
  const res = await mutate(async (list) => {
    const w = list.find((x) => x.id === id);
    if (!w) return { ok: false, code: "gone" };
    const next = { ...w };
    if (patch.name != null) next.name = clip(patch.name, LIMITS.nameChars) || prettyUrl(w.url);
    if (patch.interval != null) next.interval = clampInterval(patch.interval);
    if (patch.url != null) {
      const url = String(patch.url).trim();
      if (!isWatchable(url) || url.length > LIMITS.urlChars) return { ok: false, code: "bad-url" };
      next.url = url;
    }
    if (patch.selector != null) next.selector = String(patch.selector).trim().slice(0, LIMITS.selectorChars);
    if (patch.mode != null) next.mode = patch.mode === "tab" ? "tab" : "";
    if (patch.cond !== undefined) {
      next.cond = normalizeCondition(patch.cond);
      if (JSON.stringify(next.cond) !== JSON.stringify(normalizeCondition(w.cond))) next.held = 0;
    }
    if (list.some((x) => x.id !== id && x.url === next.url && x.selector === next.selector)) return { ok: false, code: "exists" };
    reset = next.url !== w.url || next.selector !== w.selector || (next.mode || "") !== (w.mode || "");
    if (reset) {
      // Another address, another part or another way of reading it: the old versions no longer compare.
      oldOrigin = originPattern(w.url);
      Object.assign(next, { lastCheck: 0, lastChange: 0, unread: 0, held: 0, error: null, warn: null, delta: null, size: 0, truncated: false, putOff: 0, nextCheck: Date.now() });
      await store.remove(KEYS.snap(id));
    } else if (next.interval !== w.interval) {
      next.nextCheck = Math.min(w.nextCheck || 0, (w.lastCheck || Date.now()) + next.interval * 60000);
    }
    Object.assign(w, next);
    return { ok: true };
  });
  if (res.ok && reset) {
    await checkWatch(id);
    await dropUnusedOrigin(oldOrigin);
  }
  return res;
}

/** Give a site permission back when no watch needs it any more. */
async function dropUnusedOrigin(origin) {
  if (!origin) return;
  const list = await getWatches();
  if (list.some((w) => originPattern(w.url) === origin)) return;
  try {
    await browser.permissions.remove({ origins: [origin] });
  } catch {
    // Already gone.
  }
}

async function deleteWatch(id) {
  let origin = "";
  await mutate((list) => {
    const i = list.findIndex((w) => w.id === id);
    if (i < 0) return;
    origin = originPattern(list[i].url);
    list.splice(i, 1);
  });
  await store.remove(KEYS.snap(id));
  await dropUnusedOrigin(origin);
  return { ok: true };
}

function setPaused(id, paused) {
  return mutate((list) => {
    const w = list.find((x) => x.id === id);
    if (!w) return { ok: false, code: "gone" };
    if (w.paused !== !!paused) w.putOff = 0; // a pause ends a run of put-off checks
    w.paused = !!paused;
    if (!w.paused) w.nextCheck = Math.min(w.nextCheck || 0, Date.now());
    return { ok: true };
  });
}

function markSeen(id) {
  return mutate((list) => {
    for (const w of list) {
      if (id != null && w.id !== id) continue;
      w.unread = 0;
      w.held = 0;
    }
    return { ok: true };
  });
}

async function importWatches(items) {
  const counts = { ok: true, added: 0, skipped: 0, invalid: 0 };
  for (const item of Array.isArray(items) ? items.slice(0, LIMITS.watches * 2) : []) {
    if (!item || typeof item !== "object") {
      counts.invalid++;
      continue;
    }
    const res = await addWatch(item, { check: false });
    if (res.ok) counts.added++;
    else if (res.code === "exists") counts.skipped++;
    else if (res.code === "full") {
      counts.full = true;
      break;
    } else counts.invalid++;
  }
  if (counts.added) runDue(); // first versions are fetched in the background, site by site
  return counts;
}

async function setSettings(patch) {
  const s = await getSettings();
  if (patch.interval != null) s.interval = clampInterval(patch.interval);
  if (patch.notify != null) {
    let allowed = false;
    try {
      allowed = await browser.permissions.contains({ permissions: ["notifications"] });
    } catch {
      allowed = false;
    }
    s.notify = !!patch.notify && allowed;
    if (s.notify) wireNotifications();
  }
  await store.set({ [KEYS.settings]: s });
  return { ok: true, settings: s };
}

/** Put the badge and the alarm right, and catch up on anything that is due. */
async function sync() {
  const list = await getWatches();
  await afterChange(list);
  if (list.some((w) => !w.paused && (w.nextCheck || 0) <= Date.now())) runDue();
  return { ok: true };
}

// -------------------------------------------------------------------- events

browser.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === TICK) return runDue();
  return undefined;
});

browser.runtime.onMessage.addListener((msg, sender) => {
  if (!msg || typeof msg.type !== "string" || sender.id !== browser.runtime.id) return undefined;
  const fromOwnPage = typeof sender.url === "string" && sender.url.startsWith(EXT_ORIGIN);
  if (!fromOwnPage) {
    // A web page's tab: only the picker talks from there, and only about a pick the user started.
    switch (msg.type) {
      case "pick:chosen":
        return pickChosen(msg, sender);
      case "pick:whole":
        return pickWhole(sender);
      case "pick:cancel":
        return pickingFor(sender).then((p) => (p ? store.remove(KEYS.pending) : null)).then(() => ({ ok: true }));
      default:
        return undefined;
    }
  }
  switch (msg.type) {
    case "add:begin":
      return beginAdd(msg);
    case "add:permission":
      return permissionAnswer(msg);
    case "watch:add":
      return addWatch(msg.spec || {}).then((res) => describe(res, "this page"));
    case "watch:update":
      return updateWatch(msg.id, msg.patch || {});
    case "watch:delete":
      return deleteWatch(msg.id);
    case "watch:pause":
      return setPaused(msg.id, msg.paused);
    case "watch:check":
      return checkWatch(msg.id).then((r) => (r
        ? { ok: true, changed: r.changed, quiet: r.quiet, postponed: r.postponed, error: r.error }
        : { ok: false, code: "gone" }));
    case "check:all":
      return getWatches()
        .then((list) => checkMany(list.filter((w) => !w.paused).map((w) => w.id)))
        .then((rs) => ({ ok: true, checked: rs.length, changed: rs.filter((r) => r.changed).length }));
    case "watch:seen":
      return markSeen(msg.id);
    case "seen:all":
      return markSeen(null);
    case "import":
      return importWatches(msg.watches);
    case "settings:set":
      return setSettings(msg.patch || {});
    case "sync":
      return sync();
    default:
      return undefined;
  }
});

browser.permissions.onAdded.addListener((added) => {
  if (added.permissions && added.permissions.includes("notifications")) wireNotifications();
  if (added.origins && added.origins.length) return completePending();
  return undefined;
});

browser.permissions.onRemoved.addListener(async (removed) => {
  if (removed.permissions && removed.permissions.includes("notifications")) {
    const s = await getSettings();
    if (s.notify) await store.set({ [KEYS.settings]: { ...s, notify: false } });
  }
});

browser.runtime.onInstalled.addListener(() => sync());
browser.runtime.onStartup.addListener(() => sync());

wireNotifications();
closeLeftoverTab();
