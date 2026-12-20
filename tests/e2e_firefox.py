"""End-to-end test of Heron in a real Firefox (Selenium + geckodriver).

  python -m pip install selenium pillow      (once, ideally in a venv)
  python tools/release.py build
  python tests/e2e_firefox.py [main] [prompt] [suspend] [control] [tab] [cond]

Installs the built zip (extracted, by path) as a temporary add-on in throwaway
profiles and watches pages served by tests/server.py under made-up host names
(network.dns.localDomains). The server's pages change between checks. Every
browser runs headless and muted.

Sessions (all run when none is named):
  main     the whole add-on with the popup driven from a tab: add, detect and
           not detect, one part, the picker, pages drawn by JavaScript, the
           schedule, pause, problems, limits, notifications, edit, delete,
           export and import
  prompt   the real toolbar popup and Firefox's real permission prompt: denied,
           then allowed, for exactly one site
  suspend  the background page is stopped by Firefox after 2 s without work:
           the alarm wakes it and everything is read back from storage; a check
           in a tab keeps it up until it is done, and a tab left open is closed
  control  the same add-on with its content_security_policy line removed: the
           http:// check then fails, which proves the line is needed
  tab      watches that are checked in a real tab: from the picker, by address
           and by switching; what the tab reads (styles, web components, pages
           behind a sign-in), how long it waits, what goes wrong, one tab at a time
  cond     conditions: how numbers are read (tests/numbers.json), changes that
           are held back and changes that are news, the forms, the changes
           page, notifications, export and import
"""
import json
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlencode

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402
from harness import ADDON_ID, EXT, Fx, check, latest_zip, results, wait  # noqa: E402

PORT = 8961
NEWS_HOST, SHOP_HOST, APP_HOST, MISC_HOST = "news.heron.test", "shop.heron.test", "app.heron.test", "misc.heron.test"
NEWS = f"http://{NEWS_HOST}:{PORT}/news"
SHOP = f"http://{SHOP_HOST}:{PORT}"
KETTLE = f"{SHOP}/shop/kettle"
DEALS = f"{SHOP}/shop/list"
APP = f"http://{APP_HOST}:{PORT}"
MISC = f"http://{MISC_HOST}:{PORT}"
GONE_HOST = "gone.heron.test"
GONE = f"http://{GONE_HOST}:8969/"  # nothing listens on that port
EURO = "€"
st = server.STATE


def pat(host):
    return f"*://{host}/*"


def near(a, b, tol=4):
    return a is not None and b is not None and all(abs(a[k] - b[k]) <= tol for k in ("x", "y", "w", "h"))


def grow(r, by=2):
    return {"x": r["x"] - by, "y": r["y"] - by, "w": r["w"] + 2 * by, "h": r["h"] + 2 * by}


def check_now(fx, wid, timeout=15):
    """Ask for a check through the same message the "Check now" button sends, and wait for it."""
    before = (fx.by_id(wid) or {}).get("lastCheck", 0)
    res = fx.send("watch:check", id=wid)
    wait(lambda: (fx.by_id(wid) or {}).get("lastCheck", 0) > before, timeout)
    return res


def add_by_url(fx, url, name="", selector="", timeout=20, mode="", cond=None):
    """Add a watch through the form on the dashboard. `cond` is (kind, value as typed). Returns the watch."""
    fx.open_app()
    fx.xjs("document.getElementById('addUrl').value = arguments[0]; document.getElementById('addName').value = arguments[1];"
           "document.getElementById('addSelector').value = arguments[2];", url, name, selector)
    if mode:
        Select(fx.d.find_element(By.ID, "addMode")).select_by_value(mode)
    if cond:
        Select(fx.d.find_element(By.ID, "addCond")).select_by_value(cond[0])
        fx.d.find_element(By.ID, "addCondValue").send_keys(cond[1])
    n = len(fx.watches())
    fx.click("#addGo")
    wait(lambda: len(fx.watches()) > n and not fx.xjs("return document.getElementById('addGo').disabled"), timeout, 0.2)
    return fx.watch(url=url, selector=selector)


def start_pick(fx, url, title):
    """Popup (in a tab) -> "Watch one part", then wait for the picker in the page."""
    fx.open_popup(url, title)
    fx.click("#addPart")
    return wait(lambda: fx.overlay() == "picking", 8)


def pick(fx, sel, index=0, want=("ok",)):
    r = fx.rect(sel, index)
    fx.move(r["cx"] - 3, r["cy"])
    fx.click_at(r["cx"], r["cy"])
    return wait(lambda: fx.overlay() in want and fx.overlay(), 15)


def close_card(fx):
    if fx.overlay():
        fx.card_click("OK")
        wait(lambda: fx.overlay() is None, 3)


def real_panel(fx):
    """The real toolbar panel once its size holds still: [width, height] of the browser element Firefox shows the
    popup in (Firefox sizes it to the popup's content), and what the popup measures inside it."""
    sizes = []

    def still():
        sizes.append(fx.chrome("""
          const b = document.querySelector("browser.webextension-popup-browser");
          if (!b) return null;
          const r = b.getBoundingClientRect();
          return [Math.round(r.width), Math.round(r.height)];"""))
        return len(sizes) >= 3 and sizes[-1] is not None and sizes[-1] == sizes[-2] == sizes[-3]

    wait(still, 6, 0.25)
    inside = fx.frame_eval("popup", """
      const d = content.document;
      return { width: content.innerWidth, scroll: d.documentElement.scrollWidth, body: d.body.offsetWidth,
               height: d.documentElement.getBoundingClientRect().height };""")
    return (sizes[-1] if sizes else None), (inside if isinstance(inside, dict) else {})


def narrow(fx, path, width=360):
    """Lay out one of Heron's pages `width` CSS px wide, as on a phone, in a frame on the add-on page that is open.
    Returns the frame's width and how many px the page, and a dialog that is open in it, stick out sideways."""
    return fx.api("""
      const [path, width] = arguments;
      const f = document.createElement("iframe");
      f.style.cssText = "position:fixed;left:0;top:0;border:0;z-index:99;height:900px;width:" + width + "px";
      const loaded = new Promise((r) => f.addEventListener("load", r, { once: true }));
      f.src = path;
      document.body.append(f);
      try {
        await loaded;
        const doc = f.contentDocument;
        for (let i = 0; i < 80 && doc.body.dataset.ready !== "1"; i++) await new Promise((r) => setTimeout(r, 100));
        await new Promise((r) => setTimeout(r, 500));
        const root = doc.documentElement;
        const dialog = doc.querySelector("dialog[open]");
        return { ready: doc.body.dataset.ready === "1", width: f.contentWindow.innerWidth,
                 over: root.scrollWidth - root.clientWidth, dialog: dialog ? dialog.scrollWidth - dialog.clientWidth : null };
      } finally {
        f.remove();
      }""", path, width)


# =================================================================== main

def session_main(unpacked):
    downloads = Path(tempfile.mkdtemp(prefix="heron-dl-"))
    fx = Fx(unpacked, download_dir=downloads)
    try:
        st.reset()
        # ---------------------------------------------------------- install
        check("install opens no tab", fx.handles_after_install == 1, fx.handles_after_install)
        man = fx.api("return browser.runtime.getManifest();")
        check("required permissions are alarms, storage, activeTab, scripting only",
              sorted(man.get("permissions", [])) == ["activeTab", "alarms", "scripting", "storage"] and not man.get("host_permissions"),
              (man.get("permissions"), man.get("host_permissions")))
        check("notifications and site access are optional",
              man.get("optional_permissions") == ["notifications"] and man.get("optional_host_permissions") == ["*://*/*"],
              (man.get("optional_permissions"), man.get("optional_host_permissions")))
        check("own CSP without upgrade-insecure-requests",
              "upgrade-insecure-requests" not in json.dumps(man.get("content_security_policy", {}))
              and "script-src 'self'" in man["content_security_policy"]["extension_pages"])
        shipped = json.loads((unpacked / "manifest.json").read_text(encoding="utf-8"))
        check("Firefox for Android too: gecko_android in the manifest, from version 142",
              shipped["browser_specific_settings"].get("gecko_android") == {"strict_min_version": "142.0"},
              shipped["browser_specific_settings"].get("gecko_android"))
        check("no site access at install", fx.origins() == [], fx.origins())
        check("badge empty at install", fx.badge() == "", fx.badge())
        check("no alarm while nothing is watched", fx.alarms() == [], fx.alarms())

        fx.open_popup("about:config", "Advanced Preferences")
        check("popup explains pages it can't watch",
              fx.xjs("return document.getElementById('hereForm').hidden") and "can't be watched" in (fx.xtext("#hereTitle") or ""))
        check("popup: empty list hint", not fx.xjs("return document.getElementById('empty').hidden"))
        check("popup has the Ko-fi pill", fx.xjs("return document.querySelector('header [data-support]').href") == "https://ko-fi.com/carcer7378")

        # ------------------------------------------------- whole page watch
        fx.page_get(NEWS)
        fx.open_popup(NEWS, "Harbour News")
        check("popup shows the page it was opened on",
              fx.xtext("#hereTitle") == "Harbour News" and fx.xtext("#hereUrl") == f"{NEWS_HOST}:{PORT}/news", fx.xtext("#hereUrl"))
        check("popup says which site Firefox will ask about", NEWS_HOST in (fx.xtext("#hereNote") or ""), fx.xtext("#hereNote"))
        fx.click("#addPage")
        w = wait(lambda: (lambda x: x if x and x.get("lastCheck") else None)(fx.watch(url=NEWS)), 15)
        check("whole-page watch created with a first version", bool(w) and w["selector"] == "" and len(fx.versions(w["id"])) == 1, w)
        news_id = w["id"]
        check("permission asked for that one site only", fx.origins() == [pat(NEWS_HOST)], fx.origins())
        checks = st.requests("/news", checks=True)
        check("plain http:// page on a non-loopback host was fetched (own CSP works)",
              len(checks) == 1 and checks[0]["host"] == NEWS_HOST, [(c["host"], c["path"]) for c in checks])
        base = fx.text(news_id)
        check("saved text is the readable text, one line per block",
              base.split("\n")[:3] == ["Harbour News", "All the news from the waterfront", "Harbour bridge reopens after repairs"], base[:120])
        check("scripts, styles, hidden blocks and noscript are left out",
              not any(x in base for x in ("tok", "color: red", "hidden block", "invisible block", "switch on JavaScript")), base)
        check("default interval is one hour", w["interval"] == 60 and abs(w["nextCheck"] - w["lastCheck"] - 3600000) < 2000, w["interval"])
        check("popup confirms", wait(lambda: "watching this page" in (fx.xtext("#hereMsg") or ""), 5), fx.xtext("#hereMsg"))
        check("popup: button shows the page is watched",
              fx.xtext("#addPage") == "Watching this page" and fx.xjs("return document.getElementById('addPage').disabled"))
        check("page shows a confirmation", wait(lambda: fx.overlay() == "ok", 5) and "watching this page" in (fx.card() or {}).get("text", ""),
              fx.card())
        close_card(fx)
        check("confirmation closes", fx.overlay() is None)
        al = fx.alarms()
        check("one alarm, set to the next due check", len(al) == 1 and abs(al[0]["scheduledTime"] - w["nextCheck"]) < 1500, (al, w["nextCheck"]))
        check("list row: no change", fx.xjs("return document.querySelector(arguments[0]).dataset.state", fx.row(news_id)) == "ok")

        # not changed (the page's scripts, styles and tokens differ on every request)
        fx.click(fx.row(news_id, '[data-act="check"]'))
        wait(lambda: fx.by_id(news_id)["lastCheck"] > w["lastCheck"], 10)
        w2 = fx.by_id(news_id)
        check("check now: nothing changed, nothing reported",
              w2["unread"] == 0 and len(fx.versions(news_id)) == 1 and fx.badge() == "" and len(st.requests("/news", checks=True)) == 2,
              (w2["unread"], len(st.requests("/news", checks=True))))

        # changed
        st.news.insert(0, "Storm warning for Saturday night")
        st.news.remove("Road works on Quay Street until Friday")
        fx.click(fx.row(news_id, '[data-act="check"]'))
        w3 = wait(lambda: (lambda x: x if x["unread"] else None)(fx.by_id(news_id)), 10)
        check("change detected", bool(w3) and w3["unread"] == 1 and w3["changes"] == 1 and len(fx.versions(news_id)) == 2, w3)
        check("change summary counts lines", w3["delta"]["added"] == 1 and w3["delta"]["removed"] == 1
              and "Storm warning" in w3["delta"]["sample"], w3["delta"])
        check("badge shows one changed watch", fx.badge() == "1" and "1 watched page changed" in fx.title(), (fx.badge(), fx.title()))
        check("popup row says Changed with a sample",
              wait(lambda: fx.xjs("return document.querySelector(arguments[0]).dataset.state", fx.row(news_id)) == "changed", 5)
              and "Storm warning" in fx.xtext(fx.row(news_id, ".w-sample")), fx.xtext(fx.row(news_id, ".w-status")))
        check("popup offers Mark all as seen", not fx.xjs("return document.getElementById('seenAll').hidden"))

        # the diff view
        fx.open_changes(news_id)
        check("diff view: added text", fx.xtexts("#diff .r.add .t") == ["Storm warning for Saturday night"], fx.xtexts("#diff .r.add .t"))
        check("diff view: removed text", fx.xtexts("#diff .r.del .t") == ["Road works on Quay Street until Friday"], fx.xtexts("#diff .r.del .t"))
        check("diff view: counts and one change marked new",
              fx.xtext("#counts") == "1 added, 1 removed" and len(fx.xtexts("#versions button")) == 1 and fx.xtexts("#versions .new") == ["new"],
              (fx.xtext("#counts"), fx.xtexts("#versions button")))
        skips = fx.xtexts("#diff .skip")
        eq0 = len(fx.xtexts("#diff .r.eq"))
        check("diff view: a long run of unchanged text is folded away, a short one is shown", skips == ["5 unchanged lines"] and eq0 == 10, (skips, eq0))
        fx.click("#diff .skip")
        check("diff view: a fold opens on click", len(fx.xtexts("#diff .r.eq")) > eq0)
        fx.click("#showAll")
        check("diff view: show unchanged text too", fx.xtexts("#diff .skip") == [] and len(fx.xtexts("#diff .r.eq")) == 15,
              len(fx.xtexts("#diff .r.eq")))
        check("diff view: name and link to the page", fx.xtext("#name") == "Harbour News" and fx.xjs("return document.getElementById('url').href") == NEWS)
        check("opening the diff marks the watch as seen", wait(lambda: fx.by_id(news_id)["unread"] == 0, 5) and fx.badge() == "", fx.badge())

        # an edited line: word-level
        st.news[st.news.index("Ferry timetable updated for winter")] = "Ferry timetable updated for spring"
        res = check_now(fx, news_id)
        check("check now answers with the outcome",
              res == {"ok": True, "changed": True, "quiet": False, "postponed": False, "error": None}, res)
        check("diff view updates by itself", wait(lambda: len(fx.xtexts("#versions button")) == 2, 5))
        check("diff view: edited line shows the changed words",
              fx.xtexts("#diff .r.chg.old del") == ["winter"] and fx.xtexts("#diff .r.chg.new ins") == ["spring"]
              and fx.xtexts("#diff .r.chg.new .t") == ["Ferry timetable updated for spring"],
              (fx.xtexts("#diff .r.chg.old del"), fx.xtexts("#diff .r.chg.new ins")))
        fx.click('#versions button[data-index="1"]')
        check("diff view: an older change can be opened", fx.xtexts("#diff .r.add .t") == ["Storm warning for Saturday night"])
        check("diff view: Check now button", (fx.click("#check"), wait(lambda: fx.xtext("#checkMsg") == "No change.", 8))[1], fx.xtext("#checkMsg"))
        wait(lambda: fx.by_id(news_id)["unread"] == 0, 5)

        # ---------------------------------------------------- one part
        fx.page_get(f"{SHOP}/setcookie")
        fx.page_get(KETTLE)
        visit = st.requests("/shop/kettle", checks=False)
        check("the browser itself sends the site's cookie", visit and "sid=secret" in (visit[-1]["cookie"] or ""), visit[-1]["cookie"] if visit else None)
        check("picker starts from the popup", start_pick(fx, KETTLE, "Blue Kettle - Harbour Shop"), fx.overlay())
        check("second site asked for on its own", fx.origins() == [pat(NEWS_HOST), pat(SHOP_HOST)], fx.origins())
        pr = fx.rect("#price")
        fx.move(pr["cx"] - 3, pr["cy"])
        fx.move(pr["cx"], pr["cy"])
        c = wait(lambda: (lambda x: x if x and x["box"] else None)(fx.card()), 5)
        check("picker outlines the element under the pointer", bool(c) and near(c["box"], grow(pr)) and c["tag"] == f"{EURO} 24.99", c)
        check("picker shows how to use it", bool(c) and "Click the part" in (c["hint"] or ""), c and c["hint"])
        fx.keys(Keys.ARROW_UP, Keys.ARROW_UP)
        time.sleep(0.3)
        check("arrow up widens the selection", near(fx.card()["box"], grow(fx.rect(".buy"))), (fx.card()["box"], fx.rect(".buy")))
        fx.keys(Keys.ARROW_DOWN, Keys.ARROW_DOWN)
        time.sleep(0.3)
        check("arrow down narrows it again", near(fx.card()["box"], grow(pr)), fx.card()["box"])
        fx.click_at(pr["cx"], pr["cy"])
        check("picking a part saves a watch", wait(lambda: fx.overlay() == "ok", 15), fx.card())
        kw = fx.watch(url=KETTLE)
        check("watch stores a selector for the part", bool(kw) and kw["selector"] == "#price", kw and kw["selector"])
        kettle_id = kw["id"]
        check("first version is just that part's text", fx.text(kettle_id) == f"{EURO} 24.99", fx.text(kettle_id))
        ctext = (fx.card() or {}).get("text") or ""
        check("page confirms and shows what Heron sees", "watching this part" in ctext and f"It sees: “{EURO} 24.99”" in ctext, ctext)
        check("the click did not reach the page (link not followed, page handler not run)",
              fx.js("return [location.pathname, window.clicks]") == ["/shop/kettle", 0], fx.js("return [location.pathname, window.clicks]"))
        close_card(fx)
        shop_checks = st.requests(host=SHOP_HOST, checks=True)
        check("checks are sent without cookies", len(shop_checks) >= 1 and all(c["cookie"] is None for c in shop_checks),
              [c["cookie"] for c in shop_checks])

        st.stock = "Only 2 left"  # outside the watched part; the clock also changes on every request
        check_now(fx, kettle_id)
        check("a change outside the watched part is ignored", fx.by_id(kettle_id)["unread"] == 0 and len(fx.versions(kettle_id)) == 1)
        st.price = f"{EURO} 19.99"
        check_now(fx, kettle_id)
        kw = fx.by_id(kettle_id)
        check("a change inside the watched part is detected", kw["unread"] == 1 and fx.text(kettle_id) == f"{EURO} 19.99", kw["unread"])
        check("summary shows old and new value", kw["delta"]["sample"] == "24.99 → 19.99", kw["delta"])
        fx.open_changes(kettle_id)
        check("diff view of a part: old and new words",
              fx.xtexts("#diff del") == ["24.99"] and fx.xtexts("#diff ins") == ["19.99"] and "One part" in fx.xtext("#meta"),
              (fx.xtexts("#diff del"), fx.xtexts("#diff ins")))
        wait(lambda: fx.by_id(kettle_id)["unread"] == 0, 5)

        # Esc cancels
        n_before = len(fx.watches())
        start_pick(fx, KETTLE, "Blue Kettle - Harbour Shop")
        fx.keys(Keys.ESCAPE)
        check("Esc cancels picking", wait(lambda: fx.overlay() is None, 3) and len(fx.watches()) == n_before
              and "pending" not in fx.store("pending"), fx.store("pending"))

        # picking the same part again
        start_pick(fx, KETTLE, "Blue Kettle - Harbour Shop")
        check("same part twice is refused", pick(fx, "#price", want=("ok", "problem")) == "problem"
              and "Already watching" in (fx.card() or {}).get("text", "") and len(fx.watches()) == n_before, fx.card())
        close_card(fx)

        # an element without an id
        fx.page_get(DEALS)
        start_pick(fx, DEALS, "Deals - Harbour Shop")
        check("part without an id can be picked", pick(fx, ".amount", 1) == "ok", fx.card())
        dw = fx.watch(url=DEALS)
        deals_id = dw["id"]
        check("selector built from classes and position", "#" not in dw["selector"] and "nth-of-type(2)" in dw["selector"]
              and fx.text(deals_id) == "12.50", (dw["selector"], fx.text(deals_id)))
        close_card(fx)
        st.deals = [("Teapot", "17.00"), ("Mug set", "12.50"), ("Tray", "8.00")]
        check_now(fx, deals_id)
        check("neighbouring parts changing is ignored", fx.by_id(deals_id)["unread"] == 0)
        st.deals = [("Teapot", "17.00"), ("Mug set", "11.00"), ("Tray", "8.00")]
        check_now(fx, deals_id)
        check("the picked part changing is detected", fx.by_id(deals_id)["unread"] == 1 and fx.text(deals_id) == "11.00")

        # a page with a strict Content-Security-Policy
        fx.page_get(KETTLE + "?csp=1")
        start_pick(fx, KETTLE + "?csp=1", "Blue Kettle - Harbour Shop")
        check("picker works under a strict page CSP", pick(fx, ".stock") == "ok", fx.card())
        sw = fx.watch(url=KETTLE + "?csp=1")
        check("part picked by class", bool(sw) and "stock" in sw["selector"] and fx.text(sw["id"]) == "Only 2 left", sw and sw["selector"])
        close_card(fx)

        # ------------------------------------ parts drawn by JavaScript
        n_before = len(fx.watches())
        fx.page_get(f"{APP}/spa")
        start_pick(fx, f"{APP}/spa", "Harbour Live")
        check("a part drawn by JavaScript is recognised", pick(fx, "#live", want=("ok", "jsdrawn", "problem")) == "jsdrawn", fx.card())
        c = fx.card()
        check("and explained, with four ways on: the first is to watch it in a tab",
              "can't see this part" in c["text"] and "JavaScript" in c["text"] and "background tab" in c["text"]
              and [b["label"] for b in c["buttons"]] == ["Watch it in a tab", "Pick another part", "Watch the whole page", "Cancel"], c)
        check("nothing was added for it", len(fx.watches()) == n_before)
        fx.card_click("Watch the whole page")
        check("fallback: watch the whole page", wait(lambda: fx.overlay() == "ok", 15), fx.card())
        spa = fx.watch(url=f"{APP}/spa")
        check("whole-page watch on a script-drawn page carries a warning",
              bool(spa) and spa["selector"] == "" and (spa.get("warn") or {}).get("code") in ("thin", "partial")
              and "JavaScript" in (fx.card() or {}).get("text", ""), spa and spa.get("warn"))
        close_card(fx)

        fx.page_get(f"{APP}/spa2")
        start_pick(fx, f"{APP}/spa2", "Harbour Counter")
        check("an element that is in the HTML but filled in by a script is recognised too",
              pick(fx, "#count", want=("ok", "jsdrawn", "problem")) == "jsdrawn", fx.card())
        fx.card_click("Pick another part")
        check("pick another part goes back to picking", wait(lambda: fx.overlay() == "picking", 5), fx.overlay())
        check("a server-sent part of the same page works", pick(fx, "h1") == "ok" and fx.text(fx.watch(url=f"{APP}/spa2")["id"]) == "Harbour Counter",
              fx.card())
        close_card(fx)

        fx.page_get(f"{APP}/spa")
        start_pick(fx, f"{APP}/spa", "Harbour Live")
        pick(fx, "#live", want=("jsdrawn",))
        n_now = len(fx.watches())
        fx.card_click("Cancel")
        check("cancel after the warning adds nothing", wait(lambda: fx.overlay() is None, 3) and len(fx.watches()) == n_now
              and "pending" not in fx.store("pending"))

        fx.page_get(f"{APP}/half")
        fx.open_popup(f"{APP}/half", "Harbour Dashboard")
        fx.click("#addPage")
        hw = wait(lambda: (lambda x: x if x and x.get("lastCheck") else None)(fx.watch(url=f"{APP}/half")), 15)
        check("whole page mostly drawn by JavaScript: warned with a share",
              bool(hw) and (hw.get("warn") or {}).get("code") == "partial" and hw["warn"]["pct"] < 50, hw and hw.get("warn"))
        check("popup shows that warning", wait(lambda: "JavaScript" in (fx.xtext("#hereMsg") or ""), 5)
              and "JavaScript" in (fx.xtext(fx.row(hw["id"], '.note[data-role="warn"]')) or ""), fx.xtext("#hereMsg"))
        wait(lambda: fx.overlay() == "ok", 5)
        close_card(fx)
        check("three sites, each asked for on its own", fx.origins() == sorted(pat(h) for h in (NEWS_HOST, SHOP_HOST, APP_HOST)), fx.origins())

        # ------------------------------------------- schedule and pause
        fx.open_popup(NEWS, "Harbour News")
        fx.click(fx.row(news_id, '[data-act="pause"]'))
        check("pause from the list", wait(lambda: fx.by_id(news_id)["paused"] is True, 5)
              and fx.xjs("return document.querySelector(arguments[0]).dataset.state", fx.row(news_id)) == "paused")
        st.news.append("Paused headline that nobody checks")
        before = {x["id"]: x["lastCheck"] for x in fx.watches()}
        shop_ids = [x["id"] for x in fx.watches() if SHOP_HOST in x["url"]]
        t0 = time.time()
        fx.set_watches("for (const w of list) w.nextCheck = now + 3000;")
        fx.send("sync")
        al = fx.alarms()
        check("alarm follows the earliest due watch", len(al) == 1 and 1500 < al[0]["scheduledTime"] - t0 * 1000 < 4500,
              al and al[0]["scheduledTime"] - t0 * 1000)
        done = wait(lambda: all(x["lastCheck"] > before[x["id"]] for x in fx.watches() if not x["paused"]), 30, 0.3)
        check("due watches are checked by the alarm, without anyone asking", done,
              [(x["name"], x["lastCheck"] > before[x["id"]]) for x in fx.watches()])
        check("a paused watch is skipped", fx.by_id(news_id)["lastCheck"] == before[news_id] and fx.by_id(news_id)["unread"] == 0)
        run = sorted(r["t"] for r in st.requests(host=SHOP_HOST, checks=True) if r["t"] > t0)
        gaps = [b - a for a, b in zip(run, run[1:])]
        check("checks on one site are spaced out", len(run) == len(shop_ids) == 3 and all(g >= 1.4 for g in gaps), gaps)
        time.sleep(0.5)
        al = fx.alarms()
        nxt = min(x["nextCheck"] for x in fx.watches() if not x["paused"])
        check("alarm set again for the next due watch", len(al) == 1 and abs(al[0]["scheduledTime"] - nxt) < 1500, (al, nxt))

        res = check_now(fx, news_id)
        check("check now also works on a paused watch", res["changed"] is True and fx.by_id(news_id)["unread"] == 1, res)
        before_resume = fx.by_id(news_id)["lastCheck"]
        st.news.append("Headline printed after resuming")
        fx.click(fx.row(news_id, '[data-act="pause"]'))
        check("resume checks soon after", wait(lambda: fx.by_id(news_id)["paused"] is False and fx.by_id(news_id)["lastCheck"] > before_resume, 10),
              fx.by_id(news_id)["paused"])
        fx.send("watch:update", id=kettle_id, patch={"interval": 1})
        check("interval can not go below 5 minutes", fx.by_id(kettle_id)["interval"] == 5, fx.by_id(kettle_id)["interval"])
        fx.send("watch:update", id=kettle_id, patch={"interval": 60})
        fx.click("#seenAll")
        check("mark all as seen", wait(lambda: all(x["unread"] == 0 for x in fx.watches()), 5) and fx.badge() == "", fx.badge())

        # ------------------------------------------------------ problems
        flaky = add_by_url(fx, f"{MISC}/flaky", "Status page")
        check("add by address from the dashboard", bool(flaky) and flaky["name"] == "Status page"
              and fx.text(flaky["id"]) == "Status\nAll systems normal", flaky and fx.text(flaky["id"]))
        flaky_id = flaky["id"]
        check("dashboard confirms the add", "Added" in (fx.xtext("#addMsg") or ""), fx.xtext("#addMsg"))
        check("fourth site asked for from the dashboard", pat(MISC_HOST) in fx.origins(), fx.origins())
        st.flaky_status = 500
        res = check_now(fx, flaky_id)
        f1 = fx.by_id(flaky_id)
        check("server error is recorded, not reported as a change",
              res["error"] == "server" and f1["error"]["code"] == "server" and f1["error"]["count"] == 1 and f1["unread"] == 0
              and len(fx.versions(flaky_id)) == 1 and fx.badge() == "", (res, f1["error"]))
        check("the row explains the problem", "server error" in (fx.xtext(fx.row(flaky_id, '.note[data-role="error"]')) or "").lower(),
              fx.xtext(fx.row(flaky_id, ".note")))
        check_now(fx, flaky_id)
        check_now(fx, flaky_id)
        check("three failed checks in a row flag the toolbar button",
              fx.by_id(flaky_id)["error"]["count"] == 3 and fx.badge() == "!" and "needs a look" in fx.title(), (fx.badge(), fx.title()))
        st.flaky_status = 404
        check_now(fx, flaky_id)
        check("a missing page is told apart", fx.by_id(flaky_id)["error"]["code"] == "notfound" and fx.by_id(flaky_id)["error"]["count"] == 1)
        st.flaky_status = 200
        check_now(fx, flaky_id)
        f2 = fx.by_id(flaky_id)
        check("recovery clears the problem without a false change", f2["error"] is None and f2["unread"] == 0 and fx.badge() == "", (f2["error"], fx.badge()))

        gone = add_by_url(fx, GONE, "Gone site")
        check("unreachable site: watch kept, problem shown, tried again sooner",
              bool(gone) and gone["error"]["code"] == "network" and 9 * 60000 <= gone["nextCheck"] - gone["lastCheck"] <= 11 * 60000
              and "first check did not work" in (fx.xtext("#addMsg") or ""), (gone and gone["error"], fx.xtext("#addMsg")))
        gone_id = gone["id"]
        for path, code in (("/account", "login"), ("/members", "blocked"), ("/image.png", "type"), ("/huge", "toobig"), ("/slow", "timeout")):
            x = add_by_url(fx, MISC + path, "Problem " + code, timeout=40)
            check(f"{path}: recognised as '{code}'", bool(x) and (x["error"] or {}).get("code") == code and fx.versions(x["id"]) == [], x and x["error"])
            fx.send("watch:delete", id=x["id"])

        st.deals = None  # the site was rebuilt: the watched part is gone
        check_now(fx, deals_id)
        d1 = fx.by_id(deals_id)
        check("watched part gone from the page: flagged, saved versions kept",
              d1["error"]["code"] == "missing" and len(fx.versions(deals_id)) == 2 and fx.text(deals_id) == "11.00", d1["error"])
        check("a part that is gone flags the toolbar button at once", fx.badge() == "!", fx.badge())
        st.deals = [("Teapot", "17.00"), ("Mug set", "11.00"), ("Tray", "8.00")]
        check_now(fx, deals_id)
        d2 = fx.by_id(deals_id)
        check("part back: problem cleared, no false change", d2["error"] is None and d2["unread"] == 0 and len(fx.versions(deals_id)) == 2, d2)
        fx.send("seen:all")

        fx.api("await browser.permissions.remove({ origins: [arguments[0]] }); return true;", pat(NEWS_HOST))
        n_req = len(st.requests("/news", checks=True))
        check_now(fx, news_id)
        check("site access taken away: no request is made and the watch says so",
              fx.by_id(news_id)["error"]["code"] == "permission" and len(st.requests("/news", checks=True)) == n_req, fx.by_id(news_id)["error"])
        fx.open_app()
        fx.click(fx.row(news_id, '[data-act="access"]'))
        check("Give access asks for the site again and checks",
              wait(lambda: fx.by_id(news_id)["error"] is None, 10) and pat(NEWS_HOST) in fx.origins(), fx.by_id(news_id)["error"])
        fx.send("seen:all")

        # -------------------------------------------------------- limits
        big = add_by_url(fx, f"{MISC}/big", "Long report")
        big_id = big["id"]
        check("a very long page is cut at 100,000 characters and says so",
              big["truncated"] is True and 90000 < big["size"] <= 100000 and len(fx.text(big_id)) == big["size"]
              and "100,000" in (fx.xtext(fx.row(big_id, '.note[data-role="warn"]')) or ""), (big["truncated"], big["size"]))
        for mark in ("second", "third", "fourth", "fifth", "sixth"):
            st.big_mark = mark
            check_now(fx, big_id)
        vs = fx.versions(big_id)
        check("saved history of one watch stays under 400,000 characters",
              fx.by_id(big_id)["changes"] == 5 and 2 <= len(vs) <= 4 and sum(len(v["text"]) for v in vs) <= 400000
              and "sixth" in vs[-1]["text"], (len(vs), sum(len(v["text"]) for v in vs)))
        fx.send("watch:delete", id=big_id)
        check("deleting a watch deletes its saved versions", "snap:" + big_id not in fx.store(None))

        notes = add_by_url(fx, f"{MISC}/notes.txt", "Notes")
        notes_id = notes["id"]
        check("plain text files can be watched", fx.text(notes_id) == "line one\nline two", fx.text(notes_id))
        for i in range(12):
            st.notes = f"line one\nline {i}"
            check_now(fx, notes_id)
        nw = fx.by_id(notes_id)
        check("only the last 10 versions are kept", nw["changes"] == 12 and nw["unread"] == 12 and len(fx.versions(notes_id)) == 10,
              (nw["changes"], len(fx.versions(notes_id))))
        check("stats count every caught change", fx.store("stats")["stats"]["changes"] >= 12, fx.store("stats"))
        lat = add_by_url(fx, f"{MISC}/latin1", "Menu")
        check("page in ISO-8859-1 is decoded with its own character set", fx.text(lat["id"]) == "Café crème à volonté", fx.text(lat["id"]))
        meta = add_by_url(fx, f"{MISC}/meta-latin1", "Menu 2")
        check("character set from a meta tag", fx.text(meta["id"]) == f"Crème brûlée {EURO} 6", fx.text(meta["id"]))
        tab = add_by_url(fx, f"{MISC}/table", "Prices")
        check("table rows become one line each",
              fx.text(tab["id"]).split("\n") == ["Item | Price | Stock", "Kettle | 24.99 | In stock", "Teapot | 18.00 | Sold out"], fx.text(tab["id"]))
        sel = add_by_url(fx, f"{MISC}/table", "Teapot row", "tbody tr:nth-of-type(2)")
        check("a part can be given as a CSS selector", bool(sel) and fx.text(sel["id"]) == "Teapot | 18.00 | Sold out", sel and fx.text(sel["id"]))
        n_before = len(fx.watches())
        fx.xjs("document.getElementById('addUrl').value = arguments[0]; document.getElementById('addSelector').value = 'div[';", f"{MISC}/table")
        fx.click("#addGo")
        check("an invalid selector is refused", wait(lambda: "not valid" in (fx.xtext("#addMsg") or ""), 3) and len(fx.watches()) == n_before)
        fx.xjs("document.getElementById('addUrl').value = 'ftp://example.com/file'; document.getElementById('addSelector').value = '';")
        fx.click("#addGo")
        check("only http and https addresses are accepted", wait(lambda: "address of a web page" in (fx.xtext("#addMsg") or ""), 3)
              and len(fx.watches()) == n_before, fx.xtext("#addMsg"))
        for x in (lat, meta, tab, sel):
            fx.send("watch:delete", id=x["id"])
        fx.send("seen:all")

        # ------------------------------------------------- notifications
        check("notifications are off and not permitted by default",
              fx.api("return await browser.permissions.contains({ permissions: ['notifications'] });") is False
              and not (fx.store("settings").get("settings") or {}).get("notify"))
        fx.open_app()
        check("the note about Android's own notification setting is not shown on a computer",
              fx.xjs("return document.getElementById('notifyAndroid').hidden") is True)
        fx.click("#notify")
        check("switching notifications on asks for the permission",
              wait(lambda: (fx.store("settings").get("settings") or {}).get("notify") is True, 5)
              and fx.api("return await browser.permissions.contains({ permissions: ['notifications'] });") is True)
        st.news.insert(0, "Regatta postponed to Sunday")
        fx.set_watches(f"for (const w of list) if (w.id === {json.dumps(news_id)}) w.nextCheck = now - 1000;")
        fx.send("sync")
        wait(lambda: fx.by_id(news_id)["unread"] == 1, 15)
        notes_all = wait(lambda: fx.api("return await browser.notifications.getAll();"), 5) or {}
        key = next((k for k in notes_all if k.startswith(f"change:{news_id}:")), None)
        check("a change found by the schedule shows a desktop notification",
              bool(key) and notes_all[key]["title"] == "Changed: Harbour News" and "Regatta postponed" in notes_all[key]["message"], notes_all)
        fx.api("for (const k of Object.keys(await browser.notifications.getAll())) await browser.notifications.clear(k); return true;")
        st.price = f"{EURO} 21.50"
        check_now(fx, kettle_id)
        time.sleep(0.5)
        check("a check the user asked for does not also notify",
              fx.by_id(kettle_id)["unread"] == 1 and fx.api("return Object.keys(await browser.notifications.getAll());") == [])
        st.news.insert(0, "Harbour office closed on Monday")
        st.price = f"{EURO} 22.00"
        st.deals = [("Teapot", "17.00"), ("Mug set", "10.00"), ("Tray", "8.00")]
        st.notes = "line one\nline last"
        four = [news_id, kettle_id, deals_id, notes_id]
        unread0 = {i: fx.by_id(i)["unread"] for i in four}
        fx.set_watches(f"for (const w of list) if ({json.dumps(four)}.includes(w.id)) w.nextCheck = now - 1000;")
        fx.send("sync")
        wait(lambda: all(fx.by_id(i)["unread"] > unread0[i] for i in four), 20, 0.3)
        many = wait(lambda: fx.api("return await browser.notifications.getAll();"), 5) or {}
        check("many changes at once give one notification, not a pile",
              len(many) == 1 and next(iter(many)).startswith("changes:") and next(iter(many.values()))["title"] == "4 watched pages changed", many)
        check("badge counts changed watches", fx.badge() == "4", fx.badge())
        fx.api("for (const k of Object.keys(await browser.notifications.getAll())) await browser.notifications.clear(k); return true;")
        fx.click("#notify")
        check("notifications can be switched off again", wait(lambda: (fx.store("settings").get("settings") or {}).get("notify") is False, 5))
        Select(fx.d.find_element(By.ID, "defEvery")).select_by_value("180")
        check("default interval setting is saved", wait(lambda: (fx.store("settings").get("settings") or {}).get("interval") == 180, 5))

        # ------------------------------------------------ popup extras
        fx.open_popup(NEWS, "Harbour News")
        check("new watches use the default interval", fx.xjs("return document.getElementById('hereEvery').value") == "180")
        check("popup is 400 px wide and nothing sticks out", fx.xjs("return [document.body.offsetWidth, document.body.scrollWidth]") == [400, 400],
              fx.xjs("return [document.body.offsetWidth, document.body.scrollWidth]"))
        check("one-time thank-you card after 10 caught changes",
              wait(lambda: fx.xjs("return !document.getElementById('supportCard').hidden"), 5) and "10 changes" in (fx.xtext("#supportCard p") or ""),
              fx.xtext("#supportCard p"))
        fx.click("#supportCard .link-btn")
        check("the card is remembered so it never repeats", 10 in (fx.store("supportNudge").get("supportNudge") or {}).get("seen", []))
        before = {x["id"]: x["lastCheck"] for x in fx.watches()}
        fx.click("#checkAll")
        check("Check all now checks every watch that is not paused",
              wait(lambda: all(x["lastCheck"] > before[x["id"]] for x in fx.watches() if not x["paused"]) and fx.xtext("#checkAll") == "Check all now", 40, 0.3),
              [(x["name"], x["lastCheck"] > before[x["id"]]) for x in fx.watches()])

        # ---------------------------------------------------------- edit
        handles = set(fx.d.window_handles)
        fx.click(fx.row(kettle_id, '[data-act="edit"]'))
        new = wait(lambda: set(fx.d.window_handles) - handles, 5)
        fx.d.switch_to.window(next(iter(new)))
        fx.ready()
        check("Edit in the popup opens the edit form on the dashboard",
              wait(lambda: fx.d.execute_script("return document.getElementById('editDialog').open"), 5)
              and fx.d.execute_script("return [editName.value, editUrl.value, editSelector.value, editEvery.value]")
              == ["Blue Kettle - Harbour Shop", KETTLE, "#price", "60"],
              fx.d.execute_script("return [editName.value, editUrl.value, editSelector.value, editEvery.value]"))
        fx.d.execute_script("editName.value = 'Kettle price';")
        Select(fx.d.find_element(By.ID, "editEvery")).select_by_value("15")
        nver = len(fx.versions(kettle_id)) if False else None
        fx.d.find_element(By.ID, "editSave").click()
        wait(lambda: not fx.d.execute_script("return document.getElementById('editDialog').open"), 5)
        fx.d.close()
        fx.d.switch_to.window(fx.ext)
        ke = fx.by_id(kettle_id)
        check("rename and new interval are saved, history kept", ke["name"] == "Kettle price" and ke["interval"] == 15 and len(fx.versions(kettle_id)) >= 3,
              (ke["name"], ke["interval"], len(fx.versions(kettle_id)), nver))
        fx.open_app(f"#edit={news_id}")
        wait(lambda: fx.xjs("return document.getElementById('editDialog').open"), 5)
        fx.xjs("editUrl.value = arguments[0];", NEWS + "?edition=2")
        fx.click("#editSave")
        ne = wait(lambda: (lambda x: x if x["url"].endswith("edition=2") and x["lastCheck"] else None)(fx.by_id(news_id)), 10)
        check("a new address starts the watch over", bool(ne) and ne["unread"] == 0 and len(fx.versions(news_id)) == 1 and ne["error"] is None, ne)
        NEWS2 = NEWS + "?edition=2"

        # -------------------------------------------------------- export
        expected = [{"name": x["name"], "url": x["url"], "selector": x["selector"], "interval": x["interval"], "paused": x["paused"]} for x in fx.watches()]
        fx.send("watch:pause", id=deals_id, paused=True)
        expected = [{"name": x["name"], "url": x["url"], "selector": x["selector"], "interval": x["interval"], "paused": x["paused"]} for x in fx.watches()]
        fx.open_app()
        fx.click("#exportGo")
        files = wait(lambda: [p for p in downloads.glob("heron-watches-*.json") if p.stat().st_size > 0], 10)
        data = json.loads(files[0].read_text(encoding="utf-8")) if files else {}
        check("export writes the watch list as a file", data.get("kind") == "heron-watch-list" and data.get("version") == 1
              and sorted(data["watches"], key=lambda x: (x["url"], x["selector"])) == sorted(expected, key=lambda x: (x["url"], x["selector"])),
              data.get("watches"))
        check("export holds no page text", "24.99" not in json.dumps(data) and "Harbour bridge" not in json.dumps(data))

        # -------------------------------------------------------- delete
        fx.click(fx.row(gone_id, '[data-act="delete"]'))
        check("delete asks first", wait(lambda: fx.xtext(fx.row(gone_id, '[data-act="delete"]')) == "Delete?", 3) and fx.by_id(gone_id) is not None)
        fx.click(fx.row(gone_id, '[data-act="delete"]'))
        check("second click deletes", wait(lambda: fx.by_id(gone_id) is None, 5))
        check("site access is given back when its last watch goes", pat(GONE_HOST) not in fx.origins(), fx.origins())
        check("access for sites still watched stays", pat(SHOP_HOST) in fx.origins())
        for x in fx.watches():
            fx.send("watch:delete", id=x["id"])
        leftovers = [k for k in fx.store(None) if k.startswith("snap:")]
        check("deleting everything leaves no site access, no saved text, no alarm, no badge",
              fx.watches() == [] and fx.origins() == [] and leftovers == [] and fx.alarms() == [] and fx.badge() == "",
              (fx.origins(), leftovers, fx.alarms(), fx.badge()))

        # -------------------------------------------------------- import
        sites = {x["url"].split("/")[2].split(":")[0] for x in expected}
        fx.open_app()
        fx.d.find_element(By.ID, "importFile").send_keys(str(files[0]))
        check("import shows what is in the file before doing anything",
              wait(lambda: not fx.xjs("return document.getElementById('importPreview').hidden"), 5)
              and f"{len(expected)} watches on {len(sites)} sites" in fx.xtext("#importText") and fx.watches() == [], fx.xtext("#importText"))
        fx.click("#importGo")
        check("import restores every watch", wait(lambda: len(fx.watches()) == len(expected), 10), len(fx.watches()))
        got = [{"name": x["name"], "url": x["url"], "selector": x["selector"], "interval": x["interval"], "paused": x["paused"]} for x in fx.watches()]
        check("names, addresses, parts, intervals and pauses survive the round trip",
              sorted(got, key=lambda x: (x["url"], x["selector"])) == sorted(expected, key=lambda x: (x["url"], x["selector"])), got)
        check("import asks for exactly the sites in the file", len(sites) == 5 and fx.origins() == sorted(pat(h) for h in sites), fx.origins())
        check("imported watches get their first version in the background",
              wait(lambda: all(x["lastCheck"] or x["paused"] for x in fx.watches()), 40, 0.3)
              and fx.text(fx.watch(url=KETTLE)["id"]) == f"{EURO} 22.00", [(x["name"], x["lastCheck"]) for x in fx.watches()])
        check("a paused imported watch stays unchecked", fx.watch(url=DEALS)["paused"] is True and fx.watch(url=DEALS)["lastCheck"] == 0)
        check("import message", "Imported" in (fx.xtext("#backupMsg") or ""), fx.xtext("#backupMsg"))
        fx.d.find_element(By.ID, "importFile").send_keys(str(files[0]))
        wait(lambda: not fx.xjs("return document.getElementById('importPreview').hidden"), 5)
        fx.click("#importGo")
        check("importing the same file again adds nothing",
              wait(lambda: "already existed" in (fx.xtext("#backupMsg") or ""), 10) and len(fx.watches()) == len(expected), fx.xtext("#backupMsg"))
        bad = downloads / "not-a-list.json"
        bad.write_text("{ this is not json", encoding="utf-8")
        fx.d.find_element(By.ID, "importFile").send_keys(str(bad))
        check("a file that is not a watch list is refused", wait(lambda: "not a Heron watch list" in (fx.xtext("#backupMsg") or ""), 5)
              and fx.xjs("return document.getElementById('importPreview').hidden"), fx.xtext("#backupMsg"))
        mixed = downloads / "mixed.json"
        mixed.write_text(json.dumps({"kind": "heron-watch-list", "version": 1, "watches": [
            {"name": "Fast", "url": f"{MISC}/table", "selector": "", "interval": 1},
            {"name": "Script", "url": "javascript:alert(1)"},
            {"name": "Bad part", "url": f"{MISC}/table", "selector": "td["},
            "nonsense",
        ]}), encoding="utf-8")
        fx.d.find_element(By.ID, "importFile").send_keys(str(mixed))
        wait(lambda: not fx.xjs("return document.getElementById('importPreview').hidden"), 5)
        check("unusable entries are counted and left out", "3 entries in the file can't be used" in fx.xtext("#importText"), fx.xtext("#importText"))
        fx.click("#importGo")
        fast = wait(lambda: fx.watch(name="Fast"), 10)
        check("an imported interval below the minimum is raised to 5 minutes", bool(fast) and fast["interval"] == 5
              and len(fx.watches()) == len(expected) + 1, fast and fast["interval"])

        fx.open_app()
        check("dashboard has the Support section with the Ko-fi link",
              fx.xjs("return [...document.querySelectorAll('[data-support]')].every((a) => a.href === 'https://ko-fi.com/carcer7378')")
              and "unlocked for everyone" in fx.xtext("main"))
        check_more_addons(fx.api)
        check_milestone_card(fx.api)
        check("dashboard explains the limits, and that checking in a tab is the exception to them",
              "JavaScript" in fx.xtext("main") and "without your cookies" in fx.xtext("main")
              and "Checking in a tab is the exception" in fx.xtext("main") and "history lists it" in fx.xtext("main")
              and "A condition does not hide anything" in fx.xtext("main"))
        plain = fx.watches()
        check("no watch of this run was checked in a tab or had a condition: those are choices",
              bool(plain) and all(x.get("mode") == "" and x.get("cond") is None and x.get("held") == 0 for x in plain),
              [(x["name"], x.get("mode"), x.get("cond")) for x in plain])
        every = st.requests(checks=True)
        check("no check in the whole run carried a cookie", len(every) > 60 and all(r["cookie"] is None for r in every), len(every))
        check("every check was a GET", all(r["method"] == "GET" for r in every))

        # ------------------------------------------- a phone's width
        q = urlencode({"tab": fx.page_tab_id(), "url": KETTLE, "title": "Blue Kettle - Harbour Shop"})
        some = (fx.watch(url=GONE) or fx.watches()[0])["id"]  # a row with a problem note
        phone = {
            "popup": narrow(fx, "/popup/popup.html?" + q),
            "dashboard": narrow(fx, "/app/app.html"),
            "edit form": narrow(fx, "/app/app.html#edit=" + some),
            "changes page": narrow(fx, "/changes/changes.html?id=" + some),
        }

        def fits(m):
            return isinstance(m, dict) and m.get("ready") is True and m.get("width") == 360 and m.get("over", 99) <= 1

        check("at a phone's width (360 px) nothing sticks out sideways: popup, dashboard, edit form, changes page",
              all(fits(m) for m in phone.values()) and phone["edit form"].get("dialog") is not None
              and phone["edit form"]["dialog"] <= 1, phone)
    finally:
        fx.quit()
        shutil.rmtree(downloads, ignore_errors=True)


# ================================================================= prompt

def session_prompt(unpacked):
    """The real toolbar popup and the real permission prompt, answered like a user would."""
    fx = Fx(unpacked, auto_grant=False)
    try:
        st.reset()
        fx.page_get(NEWS)
        where = fx.click_toolbar_button()
        check("toolbar button sits in the navigation bar", where == "nav-bar", where)
        check("the real popup opens", wait(lambda: (fx.popup_panel() or "").startswith(f"{EXT}/popup/popup.html"), 5), fx.popup_panel())
        got = wait(lambda: (lambda r: r if r and r.get("text") else None)(fx.popup_read("#hereTitle")), 5)
        check("popup reads the tab through activeTab alone", bool(got) and got["text"] == "Harbour News"
              and (fx.popup_read("#hereUrl") or {}).get("text") == f"{NEWS_HOST}:{PORT}/news", got)
        # The other sessions lay popup.html out in a tab, where a rule like @media (max-width: 500px) can never match.
        # In the real panel the viewport is as wide as the popup's body, so such a rule widens the panel: only here.
        size, inside = real_panel(fx)
        check("the real toolbar panel is 400 px wide and as tall as what it shows, and nothing in it sticks out",
              bool(size) and size[0] == 400 and inside.get("width") == 400 and inside.get("body") == 400 and inside.get("scroll") == 400
              and abs(size[1] - (inside.get("height") or 0)) <= 4, (size, inside))
        fx.popup_press("#addPage")
        p = wait(fx.prompt, 8)
        texts = " | ".join(p["texts"]) if p else ""
        check("Firefox asks, naming the add-on and only this site", bool(p) and NEWS_HOST in texts and "Heron" in texts
              and "all websites" not in texts.lower() and SHOP_HOST not in texts, texts)
        print("     prompt text:", texts.encode("ascii", "replace").decode())
        fx.prompt_answer(False)
        time.sleep(1.5)
        check("answering no adds nothing and grants nothing", fx.watches() == [] and fx.origins() == [] and "pending" not in fx.store("pending"),
              (fx.watches(), fx.origins(), fx.store("pending")))
        print("     popup after 'no':", fx.popup_panel(), (fx.popup_read("#hereMsg") or {}))

        fx.to_page()
        if not fx.popup_panel():
            fx.click_toolbar_button()
            wait(lambda: (fx.popup_panel() or "").startswith(f"{EXT}/popup/popup.html"), 5)
            wait(lambda: (fx.popup_read("#hereTitle") or {}).get("text"), 5)
        fx.popup_press("#addPage")
        p = wait(fx.prompt, 8)
        check("the prompt comes again on a new try", bool(p), p)
        fx.prompt_answer(True)
        w = wait(lambda: (lambda x: x if x and x.get("lastCheck") else None)(fx.watch(url=NEWS)), 15)
        check("answering yes adds the watch with its first version", bool(w) and len(fx.versions(w["id"])) == 1, w)
        check("exactly one site was granted", fx.origins() == [pat(NEWS_HOST)], fx.origins())
        panel = fx.popup_panel()
        print("     popup after 'yes':", panel)
        if panel:
            check("the popup, still open, confirms", wait(lambda: "watching this page" in ((fx.popup_read("#hereMsg") or {}).get("text") or ""), 5),
                  fx.popup_read("#hereMsg"))
        else:
            check("the popup closed for the prompt, so the page confirms", wait(lambda: fx.overlay() == "ok", 8)
                  and "watching this page" in (fx.card() or {}).get("text", ""), fx.card())

        # one part, from the real popup: the site is already allowed, so no second prompt
        fx.page_get(NEWS)
        fx.click_toolbar_button()
        wait(lambda: (fx.popup_read("#hereTitle") or {}).get("text"), 5)
        check("popup knows this page is watched", (fx.popup_read("#addPage") or {}).get("disabled") is True
              and "Firefox will ask" not in (fx.popup_read("#hereNote") or {}).get("text", "x"), fx.popup_read("#hereNote"))
        fx.popup_press("#addPart")
        check("picker starts without a second prompt and the popup gets out of the way",
              wait(lambda: fx.overlay() == "picking", 8) and fx.prompt() is None and wait(lambda: fx.popup_panel() is None, 5), (fx.overlay(), fx.popup_panel()))
        r = fx.rect("footer p", 1)
        fx.move(r["cx"] - 3, r["cy"])
        fx.click_at(r["cx"], r["cy"])
        check("part picked after a real popup click", wait(lambda: fx.overlay() == "ok", 15)
              and fx.text(fx.watch(url=NEWS, selector=fx.watches()[-1]["selector"])["id"]) == "Contact: desk@harbour.example", fx.card())

        # a second site: its own prompt
        fx.page_get(KETTLE)
        fx.click_toolbar_button()
        wait(lambda: (fx.popup_read("#hereTitle") or {}).get("text"), 5)
        fx.popup_press("#addPart")
        p = wait(fx.prompt, 8)
        texts = " | ".join(p["texts"]) if p else ""
        check("a second site gets its own prompt", bool(p) and SHOP_HOST in texts and NEWS_HOST not in texts, texts)
        fx.prompt_answer(True)
        check("after yes the picker starts in the page", wait(lambda: fx.overlay() == "picking", 8), fx.overlay())
        check("one part on the second site", pick(fx, "#price") == "ok" and fx.origins() == [pat(NEWS_HOST), pat(SHOP_HOST)], fx.origins())

        # the dashboard asks the same way: add by address
        fx.open_app()
        fx.xjs("document.getElementById('addUrl').value = arguments[0];", f"{MISC}/table")
        fx.click("#addGo")
        p = wait(lambda: fx.prompt(ext=True), 8)
        texts = " | ".join(p["texts"]) if p else ""
        check("adding by address shows the prompt for that site only", bool(p) and MISC_HOST in texts and NEWS_HOST not in texts
              and fx.watch(url=f"{MISC}/table") is None, texts)
        fx.prompt_answer(False, ext=True)
        check("no to that prompt: nothing added, and the dashboard says why",
              wait(lambda: "Nothing was added" in (fx.xtext("#addMsg") or ""), 5) and fx.watch(url=f"{MISC}/table") is None
              and pat(MISC_HOST) not in fx.origins(), fx.xtext("#addMsg"))
        fx.click("#addGo")
        wait(lambda: fx.prompt(ext=True), 8)
        fx.prompt_answer(True, ext=True)
        check("yes: the watch is added from the dashboard",
              wait(lambda: (fx.watch(url=f"{MISC}/table") or {}).get("lastCheck"), 15) and pat(MISC_HOST) in fx.origins(), fx.origins())

        # notifications: Firefox's own prompt, and "no" leaves them off
        fx.click("#notify")
        p = wait(lambda: fx.prompt(ext=True), 8)
        texts = " | ".join(p["texts"]) if p else ""
        check("switching notifications on shows Firefox's prompt", bool(p) and "notification" in texts.lower(), texts)
        fx.prompt_answer(False, ext=True)
        check("no: notifications stay off and the box is unticked again",
              wait(lambda: "stay off" in (fx.xtext("#settingsMsg") or ""), 5) and not fx.xjs("return document.getElementById('notify').checked")
              and not (fx.store("settings").get("settings") or {}).get("notify"), fx.xtext("#settingsMsg"))
        fx.click("#notify")
        wait(lambda: fx.prompt(ext=True), 8)
        fx.prompt_answer(True, ext=True)
        check("yes: notifications are on", wait(lambda: (fx.store("settings").get("settings") or {}).get("notify") is True, 5))
    finally:
        fx.quit()


# ================================================================ suspend

def session_suspend(unpacked):
    """Firefox stops the background page after 2 s of nothing to do. Nothing may depend on it staying alive."""
    fx = Fx(unpacked, prefs={"extensions.background.idle.timeout": 2000})
    try:
        st.reset()
        fx.page_get(NEWS)
        fx.open_popup(NEWS, "Harbour News")
        fx.click("#addPage")
        w = wait(lambda: (lambda x: x if x and x.get("lastCheck") else None)(fx.watch(url=NEWS)), 15)
        wid = w["id"]
        wait(lambda: fx.overlay() == "ok", 5)
        close_card(fx)
        check("background page is stopped by Firefox when idle", wait(lambda: fx.bg_state() == "stopped", 15, 0.2), fx.bg_state())
        check("watch, saved version and alarm are still there while it is stopped",
              fx.watch(id=wid) is not None and len(fx.versions(wid)) == 1 and len(fx.alarms()) == 1 and fx.bg_state() == "stopped", fx.bg_state())

        st.news.insert(0, "Night ferry cancelled")
        fx.set_watches("for (const w of list) w.nextCheck = now + 5000;")
        t0 = time.time()
        fx.send("sync")  # wakes it to set the alarm; then it goes idle again
        asleep = wait(lambda: fx.bg_state() == "stopped", 4.5, 0.1)
        slept_at = time.time() - t0
        check("it is stopped again before the alarm is due", bool(asleep) and slept_at < 4.8 and fx.by_id(wid)["unread"] == 0, (asleep, slept_at))
        got = wait(lambda: (lambda x: x if x["unread"] else None)(fx.by_id(wid)), 15, 0.2)
        check("the alarm wakes it and the change is found from what was stored",
              bool(got) and got["unread"] == 1 and len(fx.versions(wid)) == 2 and "Night ferry cancelled" in fx.text(wid), got)
        check("the check happened when the alarm was due, not before", 4.0 <= (got["lastCheck"] / 1000 - t0) <= 9.0, got["lastCheck"] / 1000 - t0)
        check("badge set by the woken page", fx.badge() == "1", fx.badge())
        check("it stops again afterwards and the badge stays", wait(lambda: fx.bg_state() == "stopped", 15, 0.2) and fx.badge() == "1", fx.bg_state())

        # the list is drawn from storage, and a button wakes the background
        fx.open_popup(NEWS, "Harbour News")
        check("popup shows the change with the background stopped or not",
              fx.xjs("return document.querySelector(arguments[0]).dataset.state", fx.row(wid)) == "changed")
        wait(lambda: fx.bg_state() == "stopped", 15, 0.2)
        fx.click("#seenAll")
        check("a click wakes it: mark as seen", wait(lambda: fx.by_id(wid)["unread"] == 0, 8) and fx.badge() == "", fx.badge())

        # a half-finished "watch one part" survives the stop
        fx.page_get(KETTLE)
        check("picker started", start_pick(fx, KETTLE, "Blue Kettle - Harbour Shop"))
        check("stopped while the user is still choosing", wait(lambda: fx.bg_state() == "stopped", 15, 0.2)
              and (fx.store("pending").get("pending") or {}).get("stage") == "picking", fx.store("pending"))
        check("the pick still lands after the stop", pick(fx, "#price") == "ok" and (fx.watch(url=KETTLE) or {}).get("selector") == "#price", fx.card())

        # a change found while stopped again, this time for the part
        wait(lambda: fx.bg_state() == "stopped", 15, 0.2)
        st.price = f"{EURO} 18.00"
        kid = fx.watch(url=KETTLE)["id"]
        fx.set_watches(f"for (const w of list) if (w.id === {json.dumps(kid)}) w.nextCheck = now + 3500;")
        fx.send("sync")
        wait(lambda: fx.bg_state() == "stopped", 3.2, 0.1)
        check("second wake-up: the part's change is found too", wait(lambda: fx.by_id(kid)["unread"] == 1, 15, 0.2) and fx.text(kid) == f"{EURO} 18.00",
              fx.by_id(kid))

        # a check in a tab takes several times the idle timeout: the page has to stay up until it is done
        late = add_by_url(fx, f"{APP}/late", "Gate", "#late", mode="tab", timeout=30) or {}
        lid = late.get("id")
        check("a watch that is checked in a tab, added under the 2 s timeout", fx.text(lid) == "Gate opens at 9", late)
        wait(lambda: fx.bg_state() == "stopped", 15, 0.2)
        n_tabs = len(fx.tabs())
        st.late = "Gate opens at 10"
        fx.set_watches(f"for (const w of list) if (w.id === {json.dumps(lid)}) w.nextCheck = now + 3500;")
        fx.send("sync")
        asleep = wait(lambda: fx.bg_state() == "stopped", 3.2, 0.1)
        t0 = time.time()
        got = wait(lambda: (lambda x: x if x["unread"] else None)(fx.by_id(lid)), 45, 0.2)
        took = time.time() - t0
        check("woken by the alarm, a check in a tab runs to its end, well past the idle timeout",
              bool(asleep) and bool(got) and fx.text(lid) == "Gate opens at 10" and 8 <= took <= 30, (asleep, got and got["unread"], took))
        check("its tab is closed and nothing is on record to clean up",
              wait(lambda: len(fx.tabs()) == n_tabs, 5) and "checkTab" not in fx.session_store(), (len(fx.tabs()), n_tabs, fx.session_store()))

        # a background page that Firefox did stop in the middle of such a check leaves a tab behind
        wait(lambda: fx.bg_state() == "stopped", 15, 0.2)
        left = fx.api("""
          const t = await browser.tabs.create({ url: arguments[0], active: false });
          await browser.storage.session.set({ checkTab: t.id });
          return t.id;""", NEWS)
        check("a check tab is on record while the background page is stopped",
              fx.bg_state() == "stopped" and left in [t["id"] for t in fx.tabs()] and fx.session_store().get("checkTab") == left, fx.bg_state())
        fx.send("sync")
        check("when the background page starts again, it closes the tab that was left open",
              wait(lambda: left not in [t["id"] for t in fx.tabs()], 8) and "checkTab" not in fx.session_store(), fx.session_store())
    finally:
        fx.quit()


# ================================================================ control

def session_control(unpacked):
    """Heron without its content_security_policy line: Firefox's default MV3 policy upgrades http:// to https://."""
    broken = Path(tempfile.mkdtemp(prefix="heron-nocsp-"))
    shutil.copytree(unpacked, broken, dirs_exist_ok=True)
    man = json.loads((broken / "manifest.json").read_text(encoding="utf-8"))
    man.pop("content_security_policy")
    (broken / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    fx = Fx(broken)
    try:
        st.reset()
        fx.page_get(NEWS)
        fx.open_popup(NEWS, "Harbour News")
        fx.click("#addPage")
        w = wait(lambda: (lambda x: x if x and (x.get("lastCheck") or x.get("error")) else None)(fx.watch(url=NEWS)), 20)
        check("control: without the CSP line the same http:// check fails",
              bool(w) and (w["error"] or {}).get("code") == "network" and st.requests("/news", checks=True) == [],
              (w and w["error"], len(st.requests("/news", checks=True))))
    finally:
        fx.quit()
        shutil.rmtree(broken, ignore_errors=True)


# ==================================================================== tab

CHECK = "return await browser.runtime.sendMessage({ type: 'watch:check', id: arguments[0] });"
SAME = {"ok": True, "changed": False, "quiet": False, "postponed": False, "error": None}
LIVE_LINES = ["Harbour Notices", "Quay 3 is open", "Quay 6 has a new crane", "More notices", "High tide at 14:05", "Pilots on call: two",
              "Harbour master on duty: Ada"]


def tab_runs(log):
    """What a tab log holds: [(the tab as it opened, ms until it closed)], the most that were open at once, how many stayed open."""
    still, runs, most = {}, [], 0
    for e in log:
        if e["e"] == "open":
            still[e["id"]] = e
            most = max(most, len(still))
        elif e["id"] in still:
            o = still.pop(e["id"])
            runs.append((o, e["at"] - o["at"]))
    return runs, most, len(still)


def in_tab(fx, wid, timeout=40):
    """Wait until a watch has been switched to checks in a tab and has had the first one."""
    return wait(lambda: (lambda x: x if x and x.get("mode") == "tab" and (x["lastCheck"] or x["error"]) else None)(fx.by_id(wid)), timeout, 0.2)


def session_tab(unpacked):
    """Watches that are checked in a real tab: pages drawn by JavaScript and pages behind a sign-in."""
    downloads = Path(tempfile.mkdtemp(prefix="heron-dl-"))
    fx = Fx(unpacked, download_dir=downloads)
    try:
        st.reset()
        # ------------------------------------------------ from the picker
        fx.page_get(f"{APP}/spa2")
        start_pick(fx, f"{APP}/spa2", "Harbour Counter")
        state = pick(fx, "#count", want=("ok", "jsdrawn", "offer", "problem"))
        c = fx.card() or {}
        check("a part drawn by JavaScript: the card offers to watch it in a tab, first",
              state == "jsdrawn" and [b["label"] for b in c.get("buttons", [])] == ["Watch it in a tab", "Pick another part", "Watch the whole page", "Cancel"]
              and "background tab" in c.get("text", ""), c)
        loads = len(st.requests("/spa2"))
        n_tabs = len(fx.tabs())
        fx.card_click("Watch it in a tab")
        check("the page confirms", wait(lambda: fx.overlay() == "ok", 15), fx.card())
        c = fx.card() or {}
        w = fx.watch(url=f"{APP}/spa2") or {}
        sid = w.get("id")
        check("the watch is checked in a tab from now on, and the card says so",
              w.get("mode") == "tab" and w.get("selector") == "#count" and "background tab" in c.get("text", "") and "17 of 30" in c.get("text", ""),
              (w.get("mode"), w.get("selector"), c.get("text")))
        check("its first version is what the user had on screen", fx.text(sid) == "17 of 30" and w.get("error") is None and w.get("warn") is None, fx.text(sid))
        check("read from the user's own tab: no tab was opened and the page was not loaded again",
              len(fx.tabs()) == n_tabs and len(st.requests("/spa2")) == loads, (len(fx.tabs()), n_tabs, len(st.requests("/spa2")), loads))
        close_card(fx)

        # ------------------------------------------- what one check does
        loads = len(st.requests("/spa2", checks=False))
        asks = len(st.requests("/spa2", checks=True))
        before = fx.by_id(sid)["lastCheck"]
        seen_before = wait(lambda: fx.visits(f"{APP}/spa2") or None, 5) or 0
        out = fx.tab_log(CHECK, sid)
        runs, most, left = tab_runs(out["log"])
        check("a check opens one tab and closes it again", len(runs) == 1 and left == 0 and len(fx.tabs()) == n_tabs, out["log"])
        tab = runs[0][0] if runs else {}
        check("the tab is muted and stays in the background", tab.get("muted") is True and tab.get("active") is False, tab)
        wins = out["windows"]
        idle = [x for x in wins if x["state"] == "minimized"] or [x for x in wins if not x["focused"]] or wins
        looking = [x["id"] for x in wins if x["focused"] and x["state"] != "minimized"]
        check("it opens in a window the user is not looking at", len(wins) == 2 and tab.get("windowId") == idle[0]["id"]
              and tab.get("windowId") not in looking, (wins, tab.get("windowId")))
        print("     windows:", wins, "tab in", tab.get("windowId"))
        check("the page is loaded once, the way a visitor loads it, and Heron asks for nothing itself",
              len(st.requests("/spa2", checks=False)) == loads + 1 and len(st.requests("/spa2", checks=True)) == asks,
              (len(st.requests("/spa2", checks=False)), loads, len(st.requests("/spa2", checks=True)), asks))
        check("nothing changed: nothing saved, nothing reported",
              out["res"] == SAME and fx.by_id(sid)["lastCheck"] > before and len(fx.versions(sid)) == 1 and fx.badge() == "", out["res"])
        check("an unchanged page is given two seconds to show something new, then the tab closes",
              bool(runs) and 2000 <= runs[0][1] <= 6000, runs and runs[0][1])
        check("a check in a tab is a visit like any other: Firefox's history lists it",
              seen_before == 1 and wait(lambda: fx.visits(f"{APP}/spa2") == 2, 5), (seen_before, fx.visits(f"{APP}/spa2")))
        out = fx.tab_log("""
          const ask = () => browser.runtime.sendMessage({ type: "watch:check", id: arguments[0] });
          return await Promise.all([ask(), ask()]);""", sid)
        runs, most, left = tab_runs(out["log"])
        check("asked for twice at the same moment, a watch is checked once and both get the answer",
              out["res"] == [SAME, SAME] and len(runs) == 1 and left == 0, (out["res"], len(runs)))

        st.berths = "21 of 30"
        out = fx.tab_log(CHECK, sid)
        runs, most, left = tab_runs(out["log"])
        ws = fx.by_id(sid)
        check("a change the page draws with JavaScript is found",
              out["res"]["changed"] is True and fx.text(sid) == "21 of 30" and ws["unread"] == 1 and len(fx.versions(sid)) == 2 and fx.badge() == "1",
              (out["res"], fx.text(sid)))
        check("a reading that differs from the saved one is given eight seconds to settle before it counts",
              len(runs) == 1 and 8000 <= runs[0][1] <= 14000, runs and runs[0][1])
        fx.open_popup(f"{APP}/spa2", "Harbour Counter")
        check("the list says that this watch is checked in a tab",
              "in a tab" in (fx.xtext(fx.row(sid, ".w-meta")) or "")
              and fx.xjs("return document.querySelector(arguments[0]).dataset.mode", fx.row(sid)) == "tab", fx.xtext(fx.row(sid, ".w-meta")))
        fx.open_changes(sid)
        check("so does its changes page", "in a tab" in (fx.xtext("#meta") or ""), fx.xtext("#meta"))
        fx.send("seen:all")

        # --------------------------------- added by address, filled in late
        late = add_by_url(fx, f"{APP}/late", "Gate", "#late", mode="tab", timeout=30) or {}
        lid = late.get("id")
        check("added by address to be checked in a tab: a part that is filled in late is waited for",
              late.get("mode") == "tab" and late.get("error") is None and [v["text"] for v in fx.versions(lid)] == ["Gate opens at 9"],
              (late.get("mode"), late.get("error"), fx.versions(lid)))
        asked = st.requests("/late", checks=True)
        check("before its first tab Heron asks once, without cookies, whether the address is a page at all",
              len(asked) == 1 and asked[0]["cookie"] is None and len(st.requests("/late", checks=False)) == 1,
              [(r["check"], r["cookie"]) for r in st.requests("/late")])
        check("the dashboard confirms", "Added" in (fx.xtext("#addMsg") or ""), fx.xtext("#addMsg"))
        res = check_now(fx, lid, timeout=30)
        check("the empty moment before it is filled in is not taken for a change",
              res == SAME and len(fx.versions(lid)) == 1 and len(st.requests("/late", checks=True)) == 1, res)
        st.late = "Gate opens at 10"
        res = check_now(fx, lid, timeout=30)
        check("its change is found", res["changed"] is True and [v["text"] for v in fx.versions(lid)] == ["Gate opens at 9", "Gate opens at 10"],
              (res, fx.versions(lid)))

        tick = add_by_url(fx, f"{APP}/ticker", "Ticker", "#tick", mode="tab", timeout=40) or {}
        check("a part that never stops changing does not hold a check up for ever",
              bool(tick.get("lastCheck")) and (fx.text(tick.get("id")) or "").startswith("tick "), tick and fx.text(tick.get("id")))
        fx.send("watch:delete", id=tick.get("id"))

        # ------------------------- what a tab sees: styles and web components
        styled = add_by_url(fx, f"{APP}/styled", "Notices") or {}
        yid = styled.get("id")
        bg = fx.text(yid) or ""
        check("in the background: text that a style sheet hides is read, and what web components draw is not",
              all(x in bg for x in ("Quay 3 is open", "Quay 4 is closed for repairs", "Quay 5 is reserved", "Quay 7 opens in spring"))
              and "High tide" not in bg and "Ada" not in bg, bg)
        fx.open_app(f"#edit={yid}")
        wait(lambda: fx.xjs("return document.getElementById('editDialog').open"), 5)
        check("the edit form shows how the watch is checked", fx.xjs("return document.getElementById('editMode').value") == "")
        Select(fx.d.find_element(By.ID, "editMode")).select_by_value("tab")
        fx.click("#editSave")
        check("while the tab is read the form says so", wait(lambda: "background tab" in (fx.xtext("#editMsg") or ""), 3), fx.xtext("#editMsg"))
        sw = in_tab(fx, yid)
        check("switching a watch to a tab starts it over",
              bool(sw) and len(fx.versions(yid)) == 1 and sw["unread"] == 0 and sw["error"] is None
              and wait(lambda: not fx.xjs("return document.getElementById('editDialog').open"), 5), sw)
        check("in a tab: what the page hides is left out, and its web components are read, closed ones too",
              (fx.text(yid) or "").split("\n") == LIVE_LINES, fx.text(yid))
        st.tide = "15:20"
        res = check_now(fx, yid, timeout=30)
        check("a change inside a web component is found", res["changed"] is True and "High tide at 15:20" in fx.text(yid), (res, fx.text(yid)))

        spa = add_by_url(fx, f"{APP}/spa", "Live") or {}
        pid = spa.get("id")
        check("a page drawn by a script, watched in the background: next to nothing is seen, and its row offers a tab",
              (spa.get("warn") or {}).get("code") == "thin"
              and fx.xtext(fx.row(pid, '.note[data-role="warn"] [data-act="tabmode"]')) == "Check in a tab instead", (spa.get("warn"), fx.text(pid)))
        fx.click(fx.row(pid, '[data-act="tabmode"]'))
        sp = in_tab(fx, pid)
        check("one click later the whole page is read the way it is drawn",
              bool(sp) and sp["warn"] is None and sp["error"] is None
              and (fx.text(pid) or "").split("\n") == ["Harbour Live", "Ships in port right now: 42", "Drawn in your browser by a script."], fx.text(pid))
        check("and the offer is gone from its row", wait(lambda: fx.xjs("return !document.querySelector(arguments[0])", fx.row(pid, '[data-act="tabmode"]')), 5))

        # ------------------------------------------------ behind a sign-in
        fx.page_get(f"{APP}/setcookie")
        fx.page_get(f"{APP}/private")
        start_pick(fx, f"{APP}/private", "Your berth")
        state = pick(fx, "#berth", want=("ok", "jsdrawn", "offer", "problem"))
        c = fx.card() or {}
        check("a part of a page behind a sign-in: the card says why the background can not read it and offers a tab",
              state == "offer" and [b["label"] for b in c.get("buttons", [])] == ["Watch it in a tab", "Cancel"]
              and "signed in the way you are" in c.get("text", ""), c)
        fx.card_click("Watch it in a tab")
        check("the part is picked from the page the user is signed in to", wait(lambda: fx.overlay() == "ok", 15), fx.card())
        bw = next((x for x in fx.watches() if x["url"] == f"{APP}/private"), {})
        check("and read from that page", bw.get("mode") == "tab" and bw.get("selector") == "#berth"
              and fx.text(bw.get("id")) == "Berth B12, paid until Friday", (bw.get("selector"), fx.text(bw.get("id"))))
        close_card(fx)

        priv = add_by_url(fx, f"{APP}/private", "My berth") or {}
        vid = priv.get("id")
        check("in the background a page behind a sign-in can not be read",
              (priv.get("error") or {}).get("code") == "login" and fx.versions(vid) == [], priv.get("error"))
        check("the dashboard says how to watch it anyway", "Check in a tab instead" in (fx.xtext("#addMsg") or ""), fx.xtext("#addMsg"))
        check("and its row offers it", fx.xtext(fx.row(vid, '.note[data-role="error"] [data-act="tabmode"]')) == "Check in a tab instead")
        fx.open_popup(f"{APP}/private", "Your berth")
        check("the popup stays 400 px wide with that offer in a row",
              fx.xtext(fx.row(vid, '[data-act="tabmode"]')) == "Check in a tab instead"
              and fx.xjs("return [document.body.offsetWidth, document.body.scrollWidth]") == [400, 400],
              fx.xjs("return [document.body.offsetWidth, document.body.scrollWidth]"))
        fx.click(fx.row(vid, '[data-act="tabmode"]'))
        pv = in_tab(fx, vid)
        check("in a tab the page is read the way the signed-in user sees it",
              bool(pv) and pv["error"] is None and fx.text(vid) == "Your berth\nBerth B12, paid until Friday\nSigned in as the harbour master.",
              (pv and pv["error"], fx.text(vid)))
        reqs = st.requests("/private")
        check("only tabs carry the sign-in; Heron's own requests never do",
              [r["cookie"] for r in reqs if not r["check"]] == ["sid=secret", "sid=secret"]
              and [r["cookie"] for r in reqs if r["check"]] == [None, None, None], [(r["check"], r["cookie"]) for r in reqs])
        st.berth = "C3"
        res = check_now(fx, vid, timeout=30)
        check("a change behind the sign-in is found", res["changed"] is True and "Berth C3, paid until Friday" in fx.text(vid), (res, fx.text(vid)))
        fx.send("seen:all")
        fx.chrome("Services.cookies.removeAll(); return true;")
        res = check_now(fx, vid, timeout=30)
        pv = fx.by_id(vid)
        check("signed out again: the watch says so, and the sign-in page is not taken for a change",
              res["error"] == "signin" and pv["error"]["code"] == "signin" and pv["unread"] == 0 and len(fx.versions(vid)) == 2
              and "Berth C3" in fx.text(vid), (res, pv["error"]))
        fx.open_app()
        check("its row says what to do, and the toolbar button is flagged at once",
              "Sign in to the site" in (fx.xtext(fx.row(vid, '.note[data-role="error"]')) or "") and fx.badge() == "!"
              and fx.xjs("return !document.querySelector(arguments[0])", fx.row(vid, '[data-act="tabmode"]')),
              (fx.xtext(fx.row(vid, '.note[data-role="error"]')), fx.badge()))
        fx.page_get(f"{APP}/setcookie")
        res = check_now(fx, vid, timeout=30)
        check("signed in again: the problem clears without a false change",
              res == SAME and fx.by_id(vid)["error"] is None and len(fx.versions(vid)) == 2 and fx.badge() == "", (res, fx.badge()))

        # ---------------------------------------------- problems in a tab
        fl = add_by_url(fx, f"{SHOP}/flaky", "Status page", mode="tab", timeout=30) or {}
        fid = fl.get("id")
        check("a page on a second site, checked in a tab", fx.text(fid) == "Status\nAll systems normal" and pat(SHOP_HOST) in fx.origins(), fx.text(fid))
        for status, code in ((404, "notfound"), (500, "server")):
            st.flaky_status = status
            res = check_now(fx, fid, timeout=30)
            check(f"an error page ({status}) in a tab is a problem of the watch, not a change",
                  res["error"] == code and fx.by_id(fid)["error"]["code"] == code and len(fx.versions(fid)) == 1, (res, fx.by_id(fid)["error"]))
        st.flaky_status = 200
        res = check_now(fx, fid, timeout=30)
        check("and when the page is back that is no change either", res == SAME and fx.by_id(fid)["error"] is None, res)

        away = add_by_url(fx, f"{APP}/away", "Moved", mode="tab", timeout=40) or {}
        check("an address that forwards to another site: Heron's tab may not read there, and the watch says so",
              (away.get("error") or {}).get("code") == "offsite" and fx.versions(away.get("id")) == [] and pat(MISC_HOST) not in fx.origins(),
              away.get("error"))
        fx.send("watch:delete", id=away.get("id"))
        for path in ("/file.zip", "/image.png"):
            x = add_by_url(fx, APP + path, "Not a page", mode="tab", timeout=30) or {}
            check(f"{path} to be checked in a tab: recognised before any tab is opened for it",
                  (x.get("error") or {}).get("code") == "type" and st.requests(path, checks=False) == [],
                  (x.get("error"), len(st.requests(path, checks=False))))
            fx.send("watch:delete", id=x.get("id"))
        check("so nothing was downloaded", list(downloads.iterdir()) == [], list(downloads.iterdir()))
        gone = add_by_url(fx, GONE, "Gone site", mode="tab", timeout=60) or {}
        check("a site that does not answer is a network problem in a tab too, and is tried again sooner",
              (gone.get("error") or {}).get("code") == "network" and 9 * 60000 <= gone["nextCheck"] - gone["lastCheck"] <= 11 * 60000,
              gone.get("error"))
        fx.send("watch:delete", id=gone.get("id"))

        # ---------------------------------- the user closes Heron's tab
        before = fx.by_id(sid)
        out = fx.api("""
          const shut = (t) => { browser.tabs.remove(t.id); };
          browser.tabs.onCreated.addListener(shut);
          try { return await browser.runtime.sendMessage({ type: "watch:check", id: arguments[0] }); }
          finally { browser.tabs.onCreated.removeListener(shut); }""", sid)
        after = fx.by_id(sid)
        check("the user closes Heron's tab in the middle of a check: the check is put off, and that is no problem of the watch",
              out == {**SAME, "postponed": True} and after["error"] is None and after["lastCheck"] == before["lastCheck"]
              and 0 < after["nextCheck"] - time.time() * 1000 <= 10 * 60000 + 2000, (out, after["error"], after["nextCheck"] - time.time() * 1000))

        # put off again and again: never for ever without a word
        fx.set_watches(f"for (const w of list) if (w.id === {json.dumps(sid)}) w.putOff = now - 25 * 3600000;")
        out = fx.api("""
          const shut = (t) => { browser.tabs.remove(t.id); };
          browser.tabs.onCreated.addListener(shut);
          try { return await browser.runtime.sendMessage({ type: "watch:check", id: arguments[0] }); }
          finally { browser.tabs.onCreated.removeListener(shut); }""", sid)
        after = fx.by_id(sid)
        fx.open_app()
        note = fx.xtext(fx.row(sid, '.note[data-role="error"]')) or ""
        check("checks in a tab put off for more than a day in a row: still put off, but now the watch's row says so",
              out == {**SAME, "postponed": True} and (after["error"] or {}).get("code") == "postponed"
              and after["lastCheck"] == before["lastCheck"] and "more than a day" in note, (out, after["error"], note))

        # ------------------------------------------------ one tab at a time
        ids = [x["id"] for x in fx.watches()]
        before = {x["id"]: x["lastCheck"] for x in fx.watches()}
        tabbed = [x for x in fx.watches() if x.get("mode") == "tab"]
        out = fx.tab_log("return await browser.runtime.sendMessage({ type: 'check:all' });")
        runs, most, left = tab_runs(out["log"])
        check("Check all now: every watch that is checked in a tab gets its tab, one after the other, never two at once",
              isinstance(out["res"], dict) and out["res"].get("checked") == len(ids) and len(runs) == len(tabbed) >= 6 and most == 1 and left == 0
              and all(x["lastCheck"] > before[x["id"]] for x in fx.watches()), (out["res"], len(runs), len(tabbed), most, left))
        check("no tab is left behind and nothing is on record to clean up", len(fx.tabs()) == n_tabs and "checkTab" not in fx.session_store(),
              (len(fx.tabs()), n_tabs, fx.session_store()))
        check("the part behind the sign-in was read in its tab as well", fx.text(bw.get("id")) == "Berth C3, paid until Friday", fx.text(bw.get("id")))
        every = st.requests(checks=True)
        check("no request of Heron's own in this run carried a cookie", len(every) >= 8 and all(r["cookie"] is None for r in every), len(every))
    finally:
        fx.quit()
        shutil.rmtree(downloads, ignore_errors=True)


# =================================================================== cond

LOGIC = [
    ({"kind": "has", "value": "in stock"}, "Blue Kettle\nIn  Stock today", True),
    ({"kind": "has", "value": "kettle in"}, "Blue Kettle\nIn stock", True),
    ({"kind": "has", "value": "in stock"}, "Sold out", False),
    ({"kind": "lacks", "value": "Sold out"}, "In stock", True),
    ({"kind": "lacks", "value": "sold OUT"}, "Sold out", False),
    ({"kind": "below", "value": 20}, "€ 19.50", True),
    ({"kind": "below", "value": 20}, "€ 20.00", False),
    ({"kind": "above", "value": 20}, "€ 20.01", True),
    ({"kind": "above", "value": 20}, "€ 19.99", False),
    ({"kind": "below", "value": 20}, "Sold out", False),
    ({"kind": "below", "value": "19,99"}, "19.98", True),
    ({"kind": "below", "value": 1300}, "1.299,00 €", True),
    ({"kind": "above", "value": 1000}, "$1,299.00", True),
    (None, "anything", True),
    ({"kind": "equals", "value": 5}, "anything", True),
    ({"kind": "has", "value": "   "}, "anything", True),
    ({"kind": "below", "value": "cheap"}, "anything", True),
]


def cond_tags(w):
    return (w["name"], w.get("mode") or "", json.dumps(w.get("cond"), sort_keys=True))


def session_cond(unpacked):
    """Conditions: a watch that speaks up only when its text, or its number, is what the user waits for."""
    downloads = Path(tempfile.mkdtemp(prefix="heron-dl-"))
    fx = Fx(unpacked, download_dir=downloads)
    try:
        st.reset()
        # ---------------------------------------- how numbers are read
        cases = json.loads((Path(__file__).resolve().parent / "numbers.json").read_text(encoding="utf-8"))
        got = fx.api("""
          const m = await import("/shared/condition.js");
          return arguments[0].map((c) => { const n = m.firstNumber(c[0]); return n ? [n.value, n.raw] : [null, null]; });""", cases)
        got = got if isinstance(got, list) else []
        wrong = [(c[0], g) for c, g in zip(cases, got) if g != [c[1], c[2]]]
        check(f"numbers are read the way people write them: {len(cases)} cases, in Firefox", len(got) == len(cases) >= 45 and not wrong, wrong[:6] or got)
        got = fx.api("""
          const m = await import("/shared/condition.js");
          return arguments[0].map((c) => m.conditionMet(m.normalizeCondition(c[0]), c[1]));""", [list(c[:2]) for c in LOGIC])
        check("contains, does not contain, below, above; a condition that can not be used is none",
              got == [c[2] for c in LOGIC], got)

        # ------------------------------------------- a price to wait for
        fx.open_app()
        opts = fx.xjs("return [...document.getElementById('addCond').options].map((o) => [o.value, o.textContent]);")
        check("the add form offers the conditions in plain words",
              opts == [["", "about every change"], ["has", "only when it contains"], ["lacks", "only when it does not contain"],
                       ["below", "only when its number is below"], ["above", "only when its number is above"]]
              and fx.xjs("return document.getElementById('addCondValue').hidden") is True, opts)
        fx.xjs("document.getElementById('addUrl').value = arguments[0]; document.getElementById('addName').value = 'Kettle';"
               "document.getElementById('addSelector').value = '#price';", KETTLE)
        Select(fx.d.find_element(By.ID, "addCond")).select_by_value("below")
        check("a number condition asks for the number and says which number of the text it means",
              fx.xjs("return document.getElementById('addCondValue').hidden") is False
              and "first number with a currency sign" in (fx.xtext("#addCondNote") or ""), fx.xtext("#addCondNote"))
        fx.click("#addGo")
        check("a condition without its number is refused",
              wait(lambda: "Enter a number" in (fx.xtext("#addMsg") or ""), 3) and fx.watches() == [], fx.xtext("#addMsg"))
        box = fx.d.find_element(By.ID, "addCondValue")
        box.send_keys("cheap")
        fx.click("#addGo")
        time.sleep(1.0)
        check("so is a number that is none", "Enter a number" in (fx.xtext("#addMsg") or "") and fx.watches() == [], fx.xtext("#addMsg"))
        box.clear()
        box.send_keys("20")
        fx.click("#addGo")
        kettle = wait(lambda: (lambda x: x if x and x.get("lastCheck") else None)(fx.watch(url=KETTLE)), 20) or {}
        kid = kettle.get("id")
        check("the watch is added with its condition",
              kettle.get("cond") == {"kind": "below", "value": 20} and kettle.get("held") == 0 and kettle.get("mode") == ""
              and fx.text(kid) == f"{EURO} 24.99", kettle)
        check("the form is cleared for the next watch",
              wait(lambda: fx.xjs("return ['addCond', 'addCondValue', 'addMode'].map((i) => document.getElementById(i).value)"
                                  ".concat(document.getElementById('addCondValue').hidden);") == ["", "", "", True], 5))
        check("its row says what it waits for", fx.xtext(fx.row(kid, '[data-role="cond"]')) == "Only when it shows a number below 20",
              fx.xtext(fx.row(kid, '[data-role="cond"]')))

        st.price = f"{EURO} 22.00"
        res = check_now(fx, kid)
        k = fx.by_id(kid)
        check("a change that does not meet the condition is saved, but is no news",
              res == {**SAME, "quiet": True} and fx.text(kid) == f"{EURO} 22.00" and len(fx.versions(kid)) == 2 and k["changes"] == 1
              and k["unread"] == 0 and k["held"] == 1 and fx.badge() == "" and not (fx.store("stats").get("stats") or {}).get("changes"),
              (res, k["unread"], k["held"], fx.badge(), fx.store("stats")))
        check("its row says that a change was held back, not that nothing changed",
              wait(lambda: fx.xtext(fx.row(kid, '[data-role="cond"]')) == "Only when it shows a number below 20 · 1 change held back", 5)
              and fx.xtext(fx.row(kid, ".chip")) == "Waiting", (fx.xtext(fx.row(kid, '[data-role="cond"]')), fx.xtext(fx.row(kid, ".chip"))))

        # ------------------------------------------- news and no news
        fx.click("#notify")
        wait(lambda: (fx.store("settings").get("settings") or {}).get("notify") is True, 5)
        deals = add_by_url(fx, DEALS, "Deals", ".deals", cond=("below", "19")) or {}
        did = deals.get("id")
        check("a condition on a longer text looks at its first number",
              fx.text(did) == "Teapot 18.00\nMug set 12.50\nTray 9.00" and deals.get("cond") == {"kind": "below", "value": 19}, (fx.text(did), deals.get("cond")))
        st.price = f"{EURO} 21.00"
        fx.set_watches(f"for (const w of list) if (w.id === {json.dumps(kid)}) w.nextCheck = now - 1000;")
        fx.send("sync")
        wait(lambda: fx.by_id(kid)["held"] == 2, 15)
        time.sleep(0.7)
        check("found by the schedule: saved again, and still no notification",
              fx.by_id(kid)["held"] == 2 and fx.by_id(kid)["unread"] == 0 and len(fx.versions(kid)) == 3 and fx.badge() == ""
              and fx.api("return Object.keys(await browser.notifications.getAll());") == [], fx.by_id(kid))
        st.price = f"{EURO} 19.50"
        st.deals = [("Teapot", "18.00"), ("Mug set", "12.50"), ("Tray", "8.00")]
        fx.set_watches("for (const w of list) w.nextCheck = now - 1000;")
        fx.send("sync")
        wait(lambda: fx.by_id(kid)["unread"] == 1 and fx.by_id(did)["unread"] == 1, 20)
        notes = wait(lambda: (lambda n: n if len(n) >= 2 else None)(fx.api("return await browser.notifications.getAll();")), 5) or {}
        by = {key.split(":")[1]: v for key, v in notes.items() if key.startswith("change:")}
        check("the change that meets the condition is news: counted, on the toolbar button, notified",
              fx.by_id(kid)["unread"] == 1 and fx.by_id(kid)["held"] == 2 and fx.badge() == "2"
              and by.get(kid, {}).get("title") == "Changed: Kettle" and by.get(kid, {}).get("message") == "21.00 → 19.50", (fx.badge(), by))
        check("where the changed line does not show it, the notification names the number the condition looked at",
              by.get(did, {}).get("message") == "Now 18.00. 9.00 → 8.00", by.get(did))
        fx.api("for (const k of Object.keys(await browser.notifications.getAll())) await browser.notifications.clear(k); return true;")
        check("only changes that were news count in the totals", (fx.store("stats").get("stats") or {}).get("changes") == 2, fx.store("stats"))

        # ------------------------------------------------ the changes page
        fx.open_changes(kid)
        check("the changes page names the condition",
              "only when the watched text then shows a number below 20" in (fx.xtext("#cond") or ""), fx.xtext("#cond"))
        tags = fx.xjs("return [...document.querySelectorAll('#versions li')].map((li) => [!!li.querySelector('.new'), !!li.querySelector('.quiet')]);")
        check("it lists every change as new since the last look, and marks the ones that did not meet the condition",
              tags == [[True, False], [True, True], [True, True]] and fx.xtexts("#versions .quiet") == ["not met", "not met"], tags)
        check("opening it marks everything as seen, the held-back changes too",
              wait(lambda: fx.by_id(kid)["unread"] == 0 and fx.by_id(kid)["held"] == 0, 5), fx.by_id(kid))
        st.price = f"{EURO} 23.00"
        fx.click("#check")
        check("Check now on that page says when a change is not what the watch waits for",
              wait(lambda: fx.xtext("#checkMsg") == "It changed, but not to what this watch waits for.", 15) and len(fx.versions(kid)) == 5,
              fx.xtext("#checkMsg"))

        # ------------------------------------------------- the edit form
        fx.open_app()
        st.price = f"{EURO} 24.00"
        check_now(fx, kid)
        check("one more change is held back", fx.by_id(kid)["held"] == 1, fx.by_id(kid))
        fx.open_app(f"#edit={kid}")
        wait(lambda: fx.xjs("return document.getElementById('editDialog').open"), 5)
        check("the edit form shows the condition, and what Heron reads from the saved text right now",
              fx.xjs("return ['editCond', 'editCondValue', 'editMode'].map((i) => document.getElementById(i).value);") == ["below", "20", ""]
              and wait(lambda: (fx.xtext("#editCondNote") or "").startswith("Heron reads 24.00 from the watched text right now."), 5),
              fx.xtext("#editCondNote"))
        Select(fx.d.find_element(By.ID, "editCond")).select_by_value("above")
        box = fx.d.find_element(By.ID, "editCondValue")
        box.clear()
        fx.click("#editSave")
        check("saving a condition without its value is refused",
              "Enter a number" in (fx.xtext("#editMsg") or "") and fx.xjs("return document.getElementById('editDialog').open")
              and fx.by_id(kid)["cond"] == {"kind": "below", "value": 20}, fx.xtext("#editMsg"))
        box.send_keys("22,5")
        fx.click("#editSave")
        check("a new condition is saved, and what was held back under the old one no longer counts",
              wait(lambda: fx.by_id(kid)["cond"] == {"kind": "above", "value": 22.5}, 5) and fx.by_id(kid)["held"] == 0
              and len(fx.versions(kid)) == 6, fx.by_id(kid))
        check("its row follows", wait(lambda: fx.xtext(fx.row(kid, '[data-role="cond"]')) == "Only when it shows a number above 22.5", 5)
              and fx.xtext(fx.row(kid, ".chip")) == "No change", (fx.xtext(fx.row(kid, '[data-role="cond"]')), fx.xtext(fx.row(kid, ".chip"))))
        st.price = f"{EURO} 25.00"
        res = check_now(fx, kid)
        check("and it is the new condition that counts", res["changed"] is True and fx.by_id(kid)["unread"] == 1, res)

        # ----------------------------------------------- words to wait for
        stock = add_by_url(fx, KETTLE, "Kettle stock", ".stock", cond=("has", "in stock")) or {}
        tid = stock.get("id")
        check("a text condition is kept as typed",
              stock.get("cond") == {"kind": "has", "value": "in stock"}
              and fx.xtext(fx.row(tid, '[data-role="cond"]')) == "Only when it contains “in stock”", stock.get("cond"))
        st.stock = "Sold out"
        res = check_now(fx, tid)
        check("contains: a change to something else is held back", res == {**SAME, "quiet": True} and fx.by_id(tid)["held"] == 1, res)
        st.stock = "Back IN  STOCK on Friday"
        res = check_now(fx, tid)
        check("contains: upper and lower case and the spacing do not matter", res["changed"] is True and fx.by_id(tid)["unread"] == 1, res)
        fx.open_app(f"#edit={tid}")
        wait(lambda: fx.xjs("return document.getElementById('editDialog').open"), 5)
        check("the edit form says whether the saved text meets a text condition",
              wait(lambda: (fx.xtext("#editCondNote") or "").startswith("The watched text contains this right now."), 5), fx.xtext("#editCondNote"))
        Select(fx.d.find_element(By.ID, "editCond")).select_by_value("lacks")
        box = fx.d.find_element(By.ID, "editCondValue")
        box.clear()
        fx.click("#editSave")
        check("a text condition without words is refused", "Enter the word" in (fx.xtext("#editMsg") or ""), fx.xtext("#editMsg"))
        box.send_keys("Sold out")
        check("the note follows the typing", (fx.xtext("#editCondNote") or "").startswith("The watched text does not contain this right now."),
              fx.xtext("#editCondNote"))
        fx.click("#editSave")
        wait(lambda: fx.by_id(tid)["cond"] == {"kind": "lacks", "value": "Sold out"}, 5)
        st.stock = "Sold out until May"
        res = check_now(fx, tid)
        check("does not contain: held back while the words are there",
              res == {**SAME, "quiet": True} and fx.by_id(tid)["held"] == 1 and fx.by_id(tid)["unread"] == 1, (res, fx.by_id(tid)["cond"]))
        st.stock = "Only 2 left"
        res = check_now(fx, tid)
        check("does not contain: news once they are gone", res["changed"] is True and fx.by_id(tid)["unread"] == 2, res)
        fx.send("watch:update", id=tid, patch={"cond": {"kind": "has", "value": "x" * 300}})
        fx.open_popup(NEWS, "Harbour News")
        check("a long condition is cut at 200 characters and does not widen the popup",
              len(fx.by_id(tid)["cond"]["value"]) == 200 and fx.xjs("return [document.body.offsetWidth, document.body.scrollWidth]") == [400, 400],
              fx.xjs("return [document.body.offsetWidth, document.body.scrollWidth]"))
        fx.send("watch:update", id=tid, patch={"cond": None})
        st.stock = "Sold out"
        res = check_now(fx, tid)
        check("without a condition every change is news again",
              res["changed"] is True and fx.by_id(tid)["cond"] is None
              and wait(lambda: fx.xjs("return !document.querySelector(arguments[0])", fx.row(tid, '[data-role="cond"]')), 5), res)

        # ------------------- in a tab, with a condition, and the backup file
        berths = add_by_url(fx, f"{APP}/spa2", "Berths", "#count", mode="tab", cond=("above", "20"), timeout=30) or {}
        bid = berths.get("id")
        check("a watch can be checked in a tab and have a condition",
              berths.get("mode") == "tab" and berths.get("cond") == {"kind": "above", "value": 20} and fx.text(bid) == "17 of 30", berths)
        st.berths = "19 of 30"
        res = check_now(fx, bid, timeout=30)
        check("in a tab too, a change that does not meet the condition is held back",
              res == {**SAME, "quiet": True} and fx.by_id(bid)["held"] == 1 and fx.text(bid) == "19 of 30", res)
        st.berths = "24 of 30"
        res = check_now(fx, bid, timeout=30)
        check("and one that meets it is news", res["changed"] is True and fx.by_id(bid)["unread"] == 1, res)
        add_by_url(fx, NEWS, "News")
        fx.open_app()
        fx.click("#exportGo")
        files = wait(lambda: [p for p in downloads.glob("heron-watches-*.json") if p.stat().st_size > 0], 10)
        data = json.loads(files[0].read_text(encoding="utf-8")) if files else {}
        by_name = {x["name"]: x for x in data.get("watches", [])}
        check("the export carries how a watch is checked and what it waits for, and nothing more for a plain watch",
              by_name.get("Berths", {}).get("mode") == "tab" and by_name.get("Berths", {}).get("cond") == {"kind": "above", "value": 20}
              and by_name.get("Kettle", {}).get("cond") == {"kind": "above", "value": 22.5} and "mode" not in by_name.get("Kettle", {"mode": 1})
              and by_name.get("Deals", {}).get("cond") == {"kind": "below", "value": 19}
              and sorted(by_name.get("News", {})) == ["interval", "name", "paused", "selector", "url"]
              and sorted(by_name.get("Kettle stock", {})) == ["interval", "name", "paused", "selector", "url"], data.get("watches"))
        before = sorted(cond_tags(x) for x in fx.watches())
        for x in fx.watches():
            fx.send("watch:delete", id=x["id"])
        fx.open_app()
        fx.d.find_element(By.ID, "importFile").send_keys(str(files[0]))
        check("the import preview says that one of the watches opens a tab, with the user's sign-in",
              wait(lambda: not fx.xjs("return document.getElementById('importPreview').hidden"), 5)
              and "One of them is checked in a tab, which opens the page with your sign-in for that site." in fx.xtext("#importText"),
              fx.xtext("#importText"))
        fx.click("#importGo")
        wait(lambda: len(fx.watches()) == len(before), 10)
        check("import brings every watch back with its way of checking and its condition",
              len(before) == 5 and sorted(cond_tags(x) for x in fx.watches()) == before, sorted(cond_tags(x) for x in fx.watches()))
        check("imported watches get their first version, the one in a tab too",
              wait(lambda: all(x["lastCheck"] for x in fx.watches()), 60, 0.3) and fx.text((fx.watch(name="Berths") or {}).get("id")) == "24 of 30",
              [(x["name"], x["lastCheck"], x["error"]) for x in fx.watches()])
        odd = downloads / "odd.json"
        odd.write_text(json.dumps({"kind": "heron-watch-list", "version": 1, "watches": [
            {"name": "Odd", "url": f"{MISC}/table", "selector": "", "interval": 60, "mode": "window", "cond": {"kind": "equals", "value": 3}},
            {"name": "Odd 2", "url": f"{MISC}/notes.txt", "cond": {"kind": "below", "value": "cheap"}},
        ]}), encoding="utf-8")
        fx.d.find_element(By.ID, "importFile").send_keys(str(odd))
        wait(lambda: not fx.xjs("return document.getElementById('importPreview').hidden"), 5)
        shown = fx.xtext("#importText")
        fx.click("#importGo")
        o1 = wait(lambda: fx.watch(name="Odd"), 10) or {}
        o2 = wait(lambda: fx.watch(name="Odd 2"), 10) or {}
        check("a file with an unknown way of checking or a condition that can not be used: the watches come in plain",
              "checked in a tab" not in shown and o1.get("mode") == "" and o1.get("cond", 1) is None and o2.get("mode") == ""
              and o2.get("cond", 1) is None, (shown, o1, o2))
        every = st.requests(checks=True)
        check("no request of Heron's own in this run carried a cookie", len(every) > 15 and all(r["cookie"] is None for r in every), len(every))
    finally:
        fx.quit()
        shutil.rmtree(downloads, ignore_errors=True)


SESSIONS = {"main": session_main, "prompt": session_prompt, "suspend": session_suspend, "control": session_control,
            "tab": session_tab, "cond": session_cond}


def check_more_addons(api):
    """Rate pill and "More free add-ons" card on the settings page that is open now.
    The expected list comes from the shared file, so a new round only flips `live` flags."""
    more = wait(lambda: api("""
      const items = [...document.querySelectorAll('#moreAddons .more-item a')];
      if (!items.length) return null;
      const rate = document.querySelector('[data-rate]');
      const all = document.querySelector('[data-more-all]');
      const m = await import('/shared/more-addons.js');
      const me = browser.runtime.id;
      const self = m.ADDONS.find((a) => a.id === me);
      const fake = [{id: 'a', live: true, android: false}, {id: 'b', live: true, android: true},
                    {id: 'self', live: true, android: true}, {id: 'c', live: false, android: true}];
      return {
        names: items.map((a) => a.querySelector('.more-name').textContent),
        expected: m.ADDONS.filter((a) => a.live && a.id !== me).map((a) => a.name),
        left_out: m.ADDONS.filter((a) => !a.live || a.id === me).map((a) => a.name),
        self_slug: self ? self.slug : null, self_live: self ? self.live : null,
        hrefs: items.map((a) => a.href),
        newTab: items.every((a) => a.target === '_blank' && a.rel === 'noopener'),
        rate: rate.hidden ? null : rate.href, rateNewTab: rate.target === '_blank',
        all: all.href,
        androidPick: m.moreAddons('self', 'android', fake).map((x) => x.id),
        desktopPick: m.moreAddons('self', 'win', fake).map((x) => x.id),
      };
    """))
    more = more if isinstance(more, dict) else {}
    check("this add-on is marked live in the shared add-on list", more.get("self_live") is True, more.get("self_slug"))
    check("settings page lists every other live add-on, in order",
          bool(more.get("names")) and more.get("names") == more.get("expected"), (more.get("names"), more.get("expected")))
    check("it leaves out itself and add-ons still in review",
          bool(more.get("names")) and not set(more["names"]) & set(more.get("left_out") or []), more.get("left_out"))
    check("each listed add-on links to its AMO page in a new tab",
          bool(more.get("hrefs")) and all(h.startswith("https://addons.mozilla.org/firefox/addon/") for h in more["hrefs"])
          and more.get("newTab") is True, more.get("hrefs"))
    check("rate link opens this add-on's own AMO page",
          bool(more.get("self_slug")) and more.get("rate") == "https://addons.mozilla.org/firefox/addon/%s/" % more.get("self_slug")
          and more.get("rateNewTab") is True, more.get("rate"))
    check("see-all link opens the author's AMO page",
          more.get("all") == "https://addons.mozilla.org/firefox/user/20013808/", more.get("all"))
    check("list skips itself and unreleased add-ons, and desktop-only ones on Android",
          more.get("desktopPick") == ["a", "b"] and more.get("androidPick") == ["b"],
          (more.get("desktopPick"), more.get("androidPick")))


def check_milestone_card(api):
    """The shared thank-you card, driven directly on the extension page that is open now:
    the first card a user ever gets asks for a rating, later ones for a tip. Leaves storage as it found it."""
    out = api("""
      const m = await import('/shared/support.js');
      const lists = await import('/shared/more-addons.js');
      const self = lists.ADDONS.find((a) => a.id === browser.runtime.id);
      const KEY = 'supportNudge';
      const saved = (await browser.storage.local.get(KEY))[KEY];
      const box = document.createElement('div');
      document.body.append(box);
      box.addEventListener('click', (e) => e.preventDefault(), true);  // a test click must not open AMO or Ko-fi
      const fact = (n) => `Fact ${n}.`;
      const stored = async () => (await browser.storage.local.get(KEY))[KEY];
      const settle = async (pred) => {
        for (let i = 0; i < 60; i++) {
          const s = await stored();
          if (s && pred(s)) return s;
          await new Promise((r) => setTimeout(r, 50));
        }
        return (await stored()) || null;
      };
      const snap = () => {
        const rate = box.querySelector('a[data-rate-ask]');
        const tip = box.querySelector('a[data-support]');
        return {
          text: box.querySelector('p') ? box.querySelector('p').textContent : '',
          rate: rate ? rate.href : null, rateLabel: rate ? rate.textContent.trim() : null,
          rateNewTab: rate ? rate.target === '_blank' && rate.rel === 'noopener' : null,
          tip: tip ? tip.href : null,
          buttons: [...box.querySelectorAll('button')].map((b) => b.textContent),
        };
      };
      const out = { slug: self ? self.slug : null, name: self ? self.name : null };
      try {
        await browser.storage.local.remove(KEY);
        out.early = await m.maybeShowMilestone(box, 4, [5, 50], fact);
        out.shown1 = await m.maybeShowMilestone(box, 5, [5, 50], fact);
        out.first = snap();
        box.querySelectorAll('button')[0].click();  // Not now
        out.after1 = await settle((s) => (s.seen || []).includes(5));
        out.hidden1 = box.hidden;
        out.again = await m.maybeShowMilestone(box, 5, [5, 50], fact);
        out.shown2 = await m.maybeShowMilestone(box, 50, [5, 50], fact);
        out.second = snap();
        box.querySelectorAll('button')[1].click();  // Don't ask again
        out.after2 = await settle((s) => s.optOut === true);
        out.afterOptOut = await m.maybeShowMilestone(box, 500, [5, 50, 500], fact);
        // Someone who saw a tip card under an older version: no rating ask recorded yet.
        await browser.storage.local.set({ [KEY]: { seen: [5], optOut: false } });
        out.shown3 = await m.maybeShowMilestone(box, 50, [5, 50], fact);
        out.third = snap();
        const link = box.querySelector('a[data-rate-ask]');
        if (link) link.click();
        out.after3 = await settle((s) => s.rateAsked === true && (s.seen || []).includes(50));
      } finally {
        if (saved === undefined) await browser.storage.local.remove(KEY);
        else await browser.storage.local.set({ [KEY]: saved });
        box.remove();
      }
      return out;
    """)
    out = out if isinstance(out, dict) else {"error": out}
    amo = "https://addons.mozilla.org/firefox/addon/%s/" % out.get("slug")
    first, second, third = (out.get(k) or {} for k in ("first", "second", "third"))
    check("thank-you card: nothing before the first milestone", out.get("early") is False, out.get("error") or out.get("early"))
    check("thank-you card: the first one a user ever gets asks for a rating, not a tip",
          out.get("shown1") is True and bool(out.get("slug")) and first.get("rate") == amo and first.get("rateNewTab") is True
          and first.get("tip") is None and first.get("rateLabel") == "\u2605 Rate %s" % out.get("name")
          and first.get("text") == "Fact 5. It's free, with no ads and no tracking. If it's useful to you, a rating on Firefox Add-ons helps other people find it."
          and first.get("buttons") == ["Not now", "Don't ask again"], first)
    check("thank-you card: 'Not now' closes it and that milestone never comes back",
          out.get("hidden1") is True and 5 in ((out.get("after1") or {}).get("seen") or [])
          and (out.get("after1") or {}).get("rateAsked") is True and out.get("again") is False, (out.get("after1"), out.get("again")))
    check("thank-you card: the next milestone asks for a tip on Ko-fi",
          out.get("shown2") is True and second.get("tip") == "https://ko-fi.com/carcer7378" and second.get("rate") is None
          and second.get("text") == "Fact 50. It's free, with no ads and no tracking. If that's worth a coffee, tips keep it maintained.", second)
    check("thank-you card: 'Don't ask again' is final",
          (out.get("after2") or {}).get("optOut") is True and out.get("afterOptOut") is False, (out.get("after2"), out.get("afterOptOut")))
    check("thank-you card: someone who saw a tip card under an older version is asked to rate once",
          out.get("shown3") is True and third.get("rate") == amo and third.get("tip") is None
          and (out.get("after3") or {}).get("rateAsked") is True and 50 in ((out.get("after3") or {}).get("seen") or []), (third, out.get("after3")))


def main():
    names = [a for a in sys.argv[1:] if a in SESSIONS] or list(SESSIONS)
    unpacked = Path(tempfile.mkdtemp(prefix="heron-e2e-"))
    with zipfile.ZipFile(latest_zip()) as z:
        z.extractall(unpacked)
    httpd = server.start(PORT)
    try:
        for name in names:
            print(f"\n=== {name}", flush=True)
            n = len(results)
            try:
                SESSIONS[name](unpacked)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name}: session ran to the end", False, repr(e)[:300])
            print(f"--- {name}: {sum(1 for _, ok in results[n:] if ok)}/{len(results) - n}", flush=True)
    finally:
        httpd.shutdown()
        shutil.rmtree(unpacked, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    for n in failed:
        print("  FAILED:", n.encode("ascii", "replace").decode())
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
