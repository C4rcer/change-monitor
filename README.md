# Heron: Website Change Monitor

Firefox add-on (desktop and Android) that watches web pages, or one part of a page, and
tells you when the text changes. Every check runs in the browser: no account,
no server, no cloud. Free, every feature unlocked, no ads, no tracking,
optional Ko-fi tip.

Why this one: the change monitor people actually use on AMO, Distill Web
Monitor (17k daily users), is freemium with a cloud account, and its AMO build
dates from 2023. Update Scanner (4k) was last updated in 2020 and Check4Change
(4k) sits at 3.6 stars. A check is one `fetch` of the page, compared with the
text saved last time, so there are no site-specific parts to break. For a page
that only shows its text once its scripts have run, or only to you when you
are signed in, a watch can be checked in a real tab instead.

Also on Firefox for Android since 0.3.0: see [Android](#android).

Not part of YouTube/Twitch Enhancer: that add-on only runs on youtube.com and
twitch.tv, has no alarms, no notifications and nothing that watches pages.

## Features

- **Watch a whole page or one part.** "Watch this page" in the popup, or
  "Watch one part": point at the part on the page, click, done. Arrow up and
  down widen and narrow the selection, Esc cancels.
- **Checks on a schedule per watch**: 5, 15 or 30 minutes, 1, 3, 6 or 12 hours,
  a day, a week. One alarm, always set to the next due watch. Checks that were
  due while Firefox was closed run when it starts.
- **Check in a tab, for pages the background can't read.** A watch can be set
  to be checked in a real tab: at every check Heron opens the page in a muted
  background tab, lets it draw itself, reads the text you would see and closes
  the tab. That covers parts drawn by JavaScript and pages behind a sign-in.
  It is offered where it helps: by the picker when the part you clicked is not
  in the server's HTML or the page needs a sign-in ("Watch it in a tab"), by a
  "Check in a tab instead" link on a watch that sees too little or is sent to a
  sign-in page, and under "How to check" in the add and edit forms.
- **Conditions.** "Tell me only when it contains / does not contain" some
  words, or "only when its number is below / above" a value, such as a price
  under 20. Every change is still saved and listed. Changes that do not meet
  the condition do not count on the toolbar button and send no notification;
  the list says how many were held back.
- **When something changes**: a number on the toolbar button (how many watches
  have something new), a "Changed" row in the popup with a one-line sample
  ("24.99 -> 19.99"), and a desktop notification if you switched that on. More than
  three changes in one run give one summary notification.
- **What changed**: a view per watch with the added text in green, the removed
  text in red, and the changed words marked inside an edited line. Unchanged
  text is folded away. The last 10 versions are kept.
- **The list**: last check, last change, pause and resume, check now, open the
  page, edit (name, address, part, interval, how to check, condition) and
  delete (two clicks).
- **Export and import** of the watch list as a JSON file (names, addresses,
  parts, intervals, how each watch is checked and its condition; never page
  text).
- **Problems are shown, not hidden**: not found, server error, blocked, needs
  sign-in, can't connect, timed out, part not found, too large, not text. A
  watch that keeps failing puts a "!" on the toolbar button.

## How a check works

This is the check every watch gets unless you choose otherwise.

1. One `GET` for the page with `credentials: "omit"`, `cache: "no-store"` and
   `referrerPolicy: "no-referrer"`, 20 s time limit, at most 5 MB.
2. The bytes are decoded with the page's own character set (header, BOM or
   `<meta>`), then parsed with `DOMParser`: nothing in the page runs and nothing
   it links to is loaded.
3. Only readable text is kept, one line per block (paragraph, heading, list
   item, table row). Scripts, styles, `noscript`, iframes, form menus and
   blocks hidden in the markup are left out, so a new tracking token or a
   changed class name never counts as a change.
4. The text is compared with the last saved version. If it differs, the new
   text is saved as a new version and the watch is marked changed.
5. The differences are worked out when you look (Myers diff by line, then by
   word inside a line that was edited).

Plain text, JSON and feeds are watched as their lines of text. Images, PDFs and
downloads are refused ("Not text").

## A check in a tab

For a watch with "How to check: in a tab". Nothing new is asked of Firefox for
it: opening, looking at and closing a tab needs no permission, and reading it
uses `scripting` with the access to that one site that was given when the watch
was added.

1. Before the first tab is ever opened for a watch, one background `GET`
   without cookies asks whether the address is a page at all. A download or an
   image is refused right there ("Not text"): a tab would download the file
   again at every check. A watch made with the picker skips this, because its
   first version is read from the tab you are looking at.
2. `tabs.create({ url, active: false, muted: true })` in a normal, non-private
   window: a minimized one if there is one, otherwise one that does not have
   the focus, otherwise the only one. One check tab is open at a time, however
   many watches are due.
3. Every 350 ms Heron looks at the tab: `tabs.get` for its state, and
   `scripting.executeScript` for a reading (the HTTP status from the page's
   Navigation Timing entry, `document.contentType`, `readyState` and the text).
   The text is read by the same `shared/text.js` the background uses, in its
   "live" mode: the page's computed styles decide what is a line of its own and
   what is hidden. `display: none`, `visibility: hidden` and the inside of a
   closed `<details>` are left out; open and closed shadow roots and slots are
   read where the page shows them.
4. When a reading counts:
   - The saved text again, held for 2 s: no change. Not at once, because a page
     may show what it showed last time and fetch the news a moment later.
   - A first reading, with nothing saved to compare it with: once the text and
     the number of things the page has fetched have both held still for 2 s.
   - A reading that differs from the saved text: 8 s after the page has loaded,
     whatever it shows then. If the page comes back to the saved text within
     that time it is "no change" after all. A frame that is filled in a moment
     later, or a part that says "Loading" first, is therefore not taken for a
     change.
   - An error status, a sign-in page or something that is not text: at once,
     as that watch's problem ("Not found", "Needs sign-in", ...). An error page
     is never saved as a version.
   - A watched part that is not in the page: after the same 8 s.
5. The tab is closed. Its id is on record in `storage.session` while it is
   open, so that a background page that was stopped halfway closes it when it
   starts again.

What it costs, plainly:

- A tab appears at the end of the tab strip of that window for a few seconds
  at every check: about 2.5 s when nothing changed, about 9 s when something
  did, 33 s at the very most (25 s to load, 8 s to settle).
- It is a real visit. The page runs its scripts and loads its pictures, ads
  and trackers as it does when you open it, the site sees a page view with
  your cookies, and Firefox lists the visit in its history.
- The saved versions of such a watch can hold what only you get to see on that
  page. They stay in this Firefox and are not in the export file.
- The tab stays in the background. A page that waits until someone looks at it
  before it draws something shows Heron less than it shows you. Firefox also
  slows timers in background tabs to one a second, which the waiting times
  above allow for.
- The default container only, and never a private window.
- Closing the tab yourself puts that check off (it is tried again within ten
  minutes) and is not counted as a problem.

## What Heron can't see, and how it tells you

- **Parts drawn by JavaScript, in the background.** A background fetch gets
  the HTML the server sends; it does not open the page or run its scripts.
  When you pick a part, Heron fetches the page the way a check would and looks
  for that part in it. If it is missing, or is there but empty, it says so on
  the spot ("Heron can't see this part in the background") and offers to watch
  it in a tab, to pick another part or to watch the whole page. For a whole
  page it compares what it fetched with the text you have on screen and warns
  when it found less than half of the words; that warning carries the "Check
  in a tab instead" link.
- **Pages behind a sign-in, in the background.** Background checks never send
  cookies, so they can not act on an account, keep a session alive or trip a
  site's security alarms, and private pages never end up in the saved versions
  by accident. A page that forwards signed-out visitors to a sign-in page is
  recognised and shown as "Needs sign-in". To watch such a page, have it
  checked in a tab: that is the one place where your sign-in is used, and it
  is a choice for each watch.
- **In a tab too:** frames inside the page, text painted into a canvas or an
  SVG picture, what a form field holds, and text that only a style sheet puts
  there (`::before`, `::after`).
- **A condition looks at one number.** The first one with a currency sign or
  code next to it, or else the first number in the watched text. The edit form
  shows which one that is right now. "1.299" and "24,990" are read as
  thousands, which is what a single mark before exactly three digits means on
  a price tag far more often than not. Watch one part, such as the price
  itself, and there is nothing to mix up.
- **Pictures and layout.** Only text is compared.
- **Anything while Firefox is closed.** Missed checks are caught up at startup.
- **Sites that refuse automatic requests** (403, 429): shown as "Blocked".
- **Noisy pages.** A whole page that prints the time or a different teaser on
  every load counts as changed every time. Pick the part you care about.

## Privacy and permissions

- Required: `alarms`, `storage`, `activeTab`, `scripting`. No site access at
  install.
- `optional_host_permissions: ["*://*/*"]` is only the ceiling Firefox needs to
  see in the manifest. What is actually asked for is `*://<that host>/*`, for
  the one site, at the moment a watch is added (popup, dashboard, import). When
  the last watch for a site is deleted, Heron removes that permission again.
- `notifications` is optional and asked for when the setting is switched on.
  Notifications are used for changes only.
- The manifest sets its own `extension_pages` CSP (`script-src 'self';
  object-src 'none'`). Firefox's MV3 default adds `upgrade-insecure-requests`,
  which silently turns every `http://` fetch into `https://`; loopback is
  exempt, so a test against 127.0.0.1 would never show it. The E2E watches an
  `http://` page on a non-loopback host name and has a control session without
  the CSP line, where the same check fails.
- The in-page picker runs only on a tab where the user pressed a button in the
  popup. Its overlay sits in a closed shadow root, is styled through the CSSOM
  only (works under a strict page CSP) and ignores untrusted (scripted) events.
- Heron's own requests never carry cookies, whichever way a watch is checked
  (the E2E looks at every one of them). A watch that is checked in a tab is the
  exception by choice: Firefox loads that tab like any other, signed in the way
  you are. No permission was added for it. Without the `tabs` permission Heron
  sees the address of a tab only on the sites it was given.
- No data leaves the browser except the checks themselves, which go straight to
  the watched pages. `data_collection_permissions: none`.

## Limits

| What | Limit | Why |
| --- | --- | --- |
| Shortest interval | 5 minutes | sites are not hammered |
| Same site | one request at a time, 1.5 s apart, 3 sites side by side | same |
| Text kept per version | first 100,000 characters (cut at a line end, flagged on the watch) | storage |
| Versions per watch | 10, and 400,000 characters in total | storage |
| Watches | 200 | storage |
| Page size | 5 MB | memory |
| Time limit per check | 20 s | below the 30 s after which Firefox stops an idle event page |
| Checks in a tab | one tab at a time | a tab is not cheap, and two would be in the way |
| A tab's page load | 25 s, then the page is read as far as it got | a page that never finishes loading must not hold a check up |
| A tab's text | 2 s unchanged for the saved text or a first reading, 8 s after loading for anything else | see "A check in a tab" |
| One watch | one check at a time | a second request waits for the check that is under way |

A check that could not connect or timed out is tried again after 10 minutes
(up to three times) instead of waiting a whole interval.

## Android

Listed for Firefox for Android since 0.3.0 (`gecko_android` in the manifest).
Heron works the same there, with these differences:

- The popup opens from Firefox's menu, Extensions, Heron, and fills the
  screen (`html.android` in `popup.css`; on a computer the panel stays 400 px).
  The number of watches with something new shows next to Heron in that menu.
- Picking one part goes by touch when the screen can not hover
  (`(hover: none)`; Firefox for Android on the emulator does not match
  `(pointer: coarse)`, so the picker does not ask about the pointer). A tap
  outlines, and buttons widen, narrow, save and cancel. Firefox shows a page
  without a viewport tag zoomed out, and the user can pinch any page: the
  picker then scales its bar, label and card by `1 / visualViewport.scale` and
  places them on the part of the page that is shown, so they keep their size
  on the screen.
- Firefox for Android has no `browser.windows`, and `tabs.create` refuses the
  whole call when it is asked for `muted`. A check in a tab opens an unmuted
  tab next to the one in front, for the few seconds the check takes. With a
  private tab in front, that tab would open privately when Heron is allowed in
  private tabs, and `tabs.create` fails with "Cannot create new tab" when it is
  not. Either way the check is put off (`private`) and tried again after 10
  minutes, or after the watch's interval when that is shorter; a watch whose checks in a tab are put off for more than a day
  says so in its row, on both platforms.
- Notifications are Android notifications: they show only if Android allows
  Firefox to post them (Settings, Apps, Firefox, Notifications). The settings
  page says so on Android.
- Checks run while Firefox runs. Android can stop Firefox in the background;
  the alarm wakes the event page again once Firefox runs.

Tested by hand on the Android emulator (Android 16, x86_64) with Firefox for
Android 162.0, with a debug copy under its own gecko id, driven over adb and
Firefox's remote debugging protocol: the popup at 360 dp wide without sideways
scrolling, Firefox's prompt for one site, picking a price by touch (also on a
zoomed-out page without a viewport tag), a background check and a check in a
tab that each found the new price, a check put off while a private tab was in
front, the notification permission prompt and a notification created by an
alarm check, and the dashboard at 360 dp without sideways scrolling.

## The background page

`background.js` is a non-persistent event page (an ES module). Firefox stops it
after about 30 s without work and starts it again for the alarm, a message or a
permission change, so all state lives in `storage.local`:

| Key | Holds |
| --- | --- |
| `watches` | the list: name, address, part (CSS selector), interval, how it is checked (`mode`: `""` or `"tab"`), condition (`cond`: `{ kind, value }` or null), paused, times, unread count, changes held back by the condition (`held`), last problem, warning |
| `snap:<id>` | the saved versions of one watch (`versions: [{ at, text }]`, oldest first) |
| `settings` | default interval, notifications on or off |
| `pending` | a "watch this page / one part" that is waiting for the permission prompt or for the click in the page |
| `lastAdd` | outcome of the last add, for the popup |
| `stats` | number of changes caught (for the one-time thank-you card) |
| `supportNudge` | which thank-you cards were shown (template) |

`storage.session` holds one thing: `checkTab`, the id of the tab a check has
open right now.

The background is the only writer of `watches`; the popup, the dashboard and
the changes view read storage and send messages. Writes are queued one after
another so two of them can not overwrite each other.

A watch is checked by one check at a time. The alarm for a new watch is set one
second ahead; a fetch is done by then, a check in a tab is not, and without
this rule the alarm opened a second tab for the same page. A scheduled run now
leaves a watch alone while it is being checked, and anyone else who asks gets
the answer of the check that is under way.

A check in a tab takes several times longer than a fetch. The event page stays
up for it by itself, because every look at the tab is an API call: in the
`suspend` session a check of about ten seconds, started by the alarm, runs to
its end under a 2 s idle timeout.

## Layout

```
src/                       everything that ships
  manifest.json
  background.js            schedule, fetch, compare, badge, notifications, messages
  content/picker.js        in-page picker and confirmation card (injected on demand)
  popup/                   toolbar popup: this page, the list
  app/                     dashboard (also the options page): list, add by address,
                           edit, settings, export and import, limits, Support
  changes/                 "what changed" view of one watch
  shared/config.js         limits, intervals, problem and warning texts
  shared/text.js           the rules for readable text; a classic script, so a check in
                           a tab can load the same file into the open page
  shared/extract.js        bytes -> text: decoding, part lookup (text rules from text.js)
  shared/condition.js      conditions: reading the number, contains, below, above
  shared/diff.js           Myers diff by line and by word
  shared/list.js           the watch list used by popup and dashboard
  shared/util.js           small helpers
  shared/base.css          colors, buttons, list
  shared/support.*         Ko-fi pill + one-time milestone card: a rating ask first, tips later (from the template)
  shared/more-addons.*     "More free add-ons" card + rate link (same file in every add-on; set `live: true` as listings are approved)
  icons/icon.svg           toolbar and add-on icon
  icons/icon-96.png        the same icon for notifications (tools/make_icon_png.py)
store-assets/listing.json  AMO listing text, category, Ko-fi contributions_url
store-assets/screenshots/  1280x800 listing images (made by tests/screenshots.py)
tests/                     real-Firefox E2E, local test server, screenshot generator
tests/numbers.json         how numbers are written, and what a condition reads from them
tools/release.py           build / lint / submit / status / contrib / screenshots
```

## Develop and test

```powershell
python tools/release.py lint                 # build + web-ext lint the zip (expect 0/0/0)
python -m pip install selenium pillow        # once, ideally in a venv, for the tests
python tests/e2e_firefox.py                  # all six sessions, 322 checks, about 5 minutes
python tests/e2e_firefox.py prompt           # one session by name
python tests/screenshots.py                  # regenerate store screenshots
```

The E2E installs the extracted built zip in throwaway headless, muted Firefox
profiles and serves pages from `tests/server.py` under made-up host names
(`network.dns.localDomains`). The pages change between checks. Result on Firefox 147.0.3
(2026-12-15, version 0.3.0): 322 of 322.

| Session | Checks | What it covers |
| --- | --- | --- |
| `main` | 176 | The whole add-on, with the popup opened in a tab and optional permissions granted without the prompt (`extensions.webextOptionalPermissionPrompts=false`; asking still takes a real click). Adding a page; a check that finds nothing although the page's scripts, styles and tokens differ on every request; a check that finds a change; the change view (added, removed, edited words, folding, older changes); picking one part with the mouse (outline, arrow keys, Esc, an element without an id, a page with a strict CSP, the same part twice); parts drawn by JavaScript; the schedule through the alarm, pause and resume, spacing on one site; every kind of problem; the storage limits; character sets, tables, plain text; notifications; edit, delete, export and import; the Ko-fi links; and that no check in the whole run carried a cookie. Offered on Firefox for Android (`gecko_android`), the note about Android's own notification setting hidden on a computer, and at a phone's width (360 px) nothing sticking out sideways on the popup, the dashboard, the edit form and the changes page. |
| `prompt` | 22 | The real toolbar button, the real popup and Firefox's real permission prompt, answered "no" and then "yes": from the popup (one site, then a second site), from the dashboard's add form, and for notifications. Shows that the prompt names exactly one site and that activeTab alone gives the popup the tab's address, and that the real toolbar panel is 400 px wide and as tall as what it shows. |
| `suspend` | 18 | `extensions.background.idle.timeout` set to 2 s. The background page is seen "stopped", the alarm wakes it on time and the change is found from what was stored, the badge survives, a click wakes it, and a half-finished "watch one part" still lands after a stop. A check in a tab that takes about ten seconds runs to its end under that timeout, and a check tab that was left on record is closed when the background page starts again. |
| `control` | 1 | The same add-on with the `content_security_policy` line removed: the `http://` check on a non-loopback host fails and the server never sees a request. |
| `tab` | 60 | Watches that are checked in a tab. From the picker on a part drawn by JavaScript (read from the user's own tab, no second load); one check opens one muted tab in the window that does not have the focus, loads the page once and closes it; how long an unchanged and a changed page are given; a part that is filled in late, one that never stops changing; what a tab reads that the background does not (style sheets, `display: contents`, a closed `<details>`, open and closed shadow roots, slots); switching in the edit form and by the "Check in a tab instead" link; a page behind a sign-in (only tabs carry the cookie, signed out and in again); 404 and 500 in a tab, a forward to another site, a download and an image (no tab, nothing downloaded), a site that does not answer; the user closing the tab; one tab at a time during "Check all now"; a watch asked for twice is checked once; that a tab check is a visit in Firefox's history; checks in a tab put off for more than a day in a row (still put off, and the watch's row says so). |
| `cond` | 45 | Conditions. How numbers are read (the 47 ways of writing one in `tests/numbers.json`, run in Firefox with the shipped module), the four kinds, the add and edit forms with their checks and their "Heron reads ... right now" line, a change that is held back and one that is news (badge, row, totals, notification, and the number in the notification), the changes page ("not met", marking as seen), a condition together with a check in a tab, export and import of both, and files with values that can not be used. |

Things measured in Firefox 147 while building this:

- The toolbar popup stays open while Firefox shows the permission prompt. The add
  is still parked in `storage.local` first and finished from `permissions.onAdded`,
  so it also works if a Firefox version closes the popup.
- The prompt for `*://host/*` reads "Access your data for sites in <host> domains".
- An alarm set a few seconds ahead fires on time and wakes a stopped event page.
- `notifications.getAll()` works headless with `alerts.useSystemBackend=false`
  (no real Windows toast during tests).
- `nsIDOMWindowUtils.sendMouseEvent` no longer exists. For a trusted click inside
  the real popup, the test runs `content.synthesizeMouseEvent("mousedown" / "mouseup", x, y, { button: 0, clickCount: 1 })`
  in a frame script on `browser.webextension-popup-browser`.
- A fetch to a `.invalid` host did not fail fast on this machine: it hung until
  the 20 s limit. The test uses a closed port on a `network.dns.localDomains`
  host for "can't connect" (about 2 s on Windows).
- `tabs.create({ active: false, muted: true })` works without the `tabs`
  permission and puts the tab at the end of the window. Right after it is made
  the tab reports `status: "complete"` with no address (about:blank), then
  `loading`. With only a site's host permission, `tab.url` and `tab.title` are
  there for that site and missing for every other.
- In such a tab `document.visibilityState` is "hidden",
  `performance.getEntriesByType("navigation")[0].responseStatus` is the page's
  HTTP status, and `openOrClosedShadowRoot` is available to the injected
  script. `innerText` does not include what is in a shadow root, which is one
  reason the text is read by walking the tree.
- A page that forwards to a site Heron has no access to: the tab finishes, its
  address is hidden and `executeScript` fails with "Missing host permission
  for the tab". A download: the tab stays blank and Firefox saves the file,
  which is why the type is asked first. A port nothing listens on: about 6.5 s
  until the tab is "complete" with the title "Problem loading page".
- A visit made in a background tab opened by an add-on is listed in Firefox's
  history like any other (`PlacesUtils.history.fetch`, one more visit a check).
- API calls from the event page keep it alive: with the idle timeout at 2 s, a
  check that looks at its tab every 350 ms for ten seconds is not interrupted.

Manual: `about:debugging#/runtime/this-firefox` -> Load Temporary Add-on -> `src/manifest.json`.

## Release

```powershell
python tools/release.py submit --notes "First release"
python tools/release.py screenshots          # after the listing exists
python tools/release.py status
```

Bump `version` in `src/manifest.json` for every later submit.
