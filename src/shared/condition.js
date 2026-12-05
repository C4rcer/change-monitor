// Conditions: a watch can be told to speak up only when the text it watches
// then says what the user is waiting for ("In stock", a price below 20).
// Every change is still saved; a condition only decides whether it is shown
// as news (the number on the toolbar button, a notification).
//
// Text arrives here the way Heron stores it: every kind of white space is one
// plain space already (see squash in text.js).
import { squash } from "./extract.js";

export const KINDS = ["has", "lacks", "below", "above"];

/** For menus: [kind, words]. "" is "no condition". */
export const KIND_LABELS = [
  ["", "about every change"],
  ["has", "only when it contains"],
  ["lacks", "only when it does not contain"],
  ["below", "only when its number is below"],
  ["above", "only when its number is above"],
];

const LETTER = /[\p{L}\p{N}]/u;
const CODES = "USD|EUR|GBP|JPY|CNY|INR|CAD|AUD|NZD|CHF|SEK|NOK|DKK|PLN|CZK|HUF|RON|BGN|RUB|UAH|TRY|ILS|BRL|MXN|ARS|CLP|ZAR|KRW|SGD|HKD|TWD|THB|AED|SAR";
// A currency sign or code right before a number ("€ 24.99", "US$5", "EUR 3")...
const MONEY_BEFORE = new RegExp("(?:\\p{Sc}|(?<![\\p{L}\\p{N}])(?:" + CODES + "))\\s?[-+−]?$", "u");
// ...or right after it ("24,99 €", "1 299 kr", "30 zł").
const MONEY_AFTER = new RegExp("^\\s?(?:\\p{Sc}|(?:" + CODES + "|kr|zł|Kč|Ft|лв|руб|TL)(?![\\p{L}\\p{N}]))", "u");

const isDigit = (ch) => ch >= "0" && ch <= "9";

/**
 * Read the number that starts at `at` (a digit) in `s`.
 * Returns { value, end } where `end` is the index after its last digit.
 *
 * "1,299.00", "1.299,00", "1 299,00" and "1'299.00" are all 1299; "24,99" and
 * "24.99" are 24.99. One mark followed by exactly three digits ("1.299",
 * "24,990") is read as a thousands mark, which is what it is on a price tag
 * far more often than not; "0.125" is still a fraction.
 */
function numberAt(s, at) {
  let i = at;
  while (i < s.length && isDigit(s[i])) i++;
  let whole = s.slice(at, i);
  let spaced = false;
  // Groups of three set apart by a space or an apostrophe: 1 299 or 1'299.
  while (whole.length <= 3 || spaced) {
    const mark = s[i];
    if (mark !== " " && mark !== "'" && mark !== "’") break;
    if (!(isDigit(s[i + 1]) && isDigit(s[i + 2]) && isDigit(s[i + 3])) || isDigit(s[i + 4])) break;
    if (!spaced && (whole.length > 3 || whole === "0")) break;
    whole += s.slice(i + 1, i + 4);
    i += 4;
    spaced = true;
  }
  // Then dots and commas, each followed by digits.
  const parts = [];
  while ((s[i] === "." || s[i] === ",") && isDigit(s[i + 1])) {
    let j = i + 1;
    while (j < s.length && isDigit(s[j])) j++;
    parts.push({ mark: s[i], digits: s.slice(i + 1, j) });
    i = j;
  }
  let text = whole;
  if (parts.length) {
    const last = parts[parts.length - 1];
    const marks = new Set(parts.map((p) => p.mark));
    const lastOnce = parts.filter((p) => p.mark === last.mark).length === 1;
    let fraction = "";
    if (marks.size === 2 && lastOnce) {
      fraction = last.digits; // 1.299,00 and 1,299.00: the mark that comes last is the decimal one
    } else if (marks.size === 1 && parts.length === 1) {
      const thousands = !spaced && last.digits.length === 3 && whole.length <= 3 && !whole.startsWith("0");
      if (!thousands) fraction = last.digits;
    } else if (marks.size === 1 && !(last.digits.length === 3 && parts.every((p) => p.digits.length === 2 || p.digits.length === 3))) {
      // Groups are threes (1,299,000), or twos before a last three (1,23,456 in India). Anything else,
      // like 12.05.2026 or 1.2.3, is not a number with groups: its first two parts are the best that can be said.
      return { value: Number(whole + "." + parts[0].digits), end: i - parts.slice(1).reduce((n, p) => n + p.digits.length + 1, 0) };
    }
    const grouped = fraction ? parts.slice(0, -1) : parts;
    text = whole + grouped.map((p) => p.digits).join("") + (fraction ? "." + fraction : "");
  }
  return { value: Number(text), end: i };
}

/**
 * The number a condition looks at: the first one with a currency sign or code
 * next to it, or else the first number in the text.
 * Returns { value, raw } (raw: the characters it was read from) or null.
 */
export function firstNumber(text) {
  const s = String(text == null ? "" : text);
  let first = null;
  let loose = null; // the first one glued to a letter ("A4", "mp3"): only if there is nothing better
  let seen = 0;
  for (let i = 0; i < s.length && seen < 400; i++) {
    if (!isDigit(s[i])) continue;
    const got = numberAt(s, i);
    seen++;
    if (Number.isFinite(got.value)) {
      const sign = s[i - 1] === "-" || s[i - 1] === "−";
      const negative = sign && !LETTER.test(s[i - 2] || "") && s[i - 2] !== "-";
      const found = { value: negative ? -got.value : got.value, raw: (negative ? "-" : "") + s.slice(i, got.end) };
      const before = s.slice(Math.max(0, i - 6), i);
      const after = s.slice(got.end, got.end + 5);
      if (MONEY_BEFORE.test(before) || MONEY_AFTER.test(after)) return found;
      const glued = LETTER.test(s[i - 1] || "") || /\p{L}/u.test(s[got.end] || "");
      if (glued) loose = loose || found;
      else first = first || found;
    }
    i = Math.max(i, got.end - 1);
  }
  return first || loose;
}

/** A stored condition made safe: { kind, value } or null (none, or not usable). */
export function normalizeCondition(raw) {
  if (!raw || typeof raw !== "object" || !KINDS.includes(raw.kind)) return null;
  if (raw.kind === "has" || raw.kind === "lacks") {
    const value = squash(typeof raw.value === "string" || typeof raw.value === "number" ? String(raw.value) : "").slice(0, 200);
    return value ? { kind: raw.kind, value } : null;
  }
  let value = raw.value;
  if (typeof value === "string") {
    const read = firstNumber(squash(value));
    value = read ? read.value : NaN;
  }
  return typeof value === "number" && Number.isFinite(value) ? { kind: raw.kind, value } : null;
}

const fold = (text) => squash(text).toLowerCase();

/** Does the watched text meet the condition? Without a condition every text does. */
export function conditionMet(cond, text) {
  if (!cond) return true;
  if (cond.kind === "has" || cond.kind === "lacks") {
    const found = fold(text).includes(fold(cond.value));
    return cond.kind === "has" ? found : !found;
  }
  const read = firstNumber(text);
  if (!read) return false;
  return cond.kind === "below" ? read.value < cond.value : read.value > cond.value;
}

/** "contains “In stock”", "shows a number below 20": for lists and messages. */
export function conditionLabel(cond) {
  if (!cond) return "";
  if (cond.kind === "has") return `contains “${cond.value}”`;
  if (cond.kind === "lacks") return `does not contain “${cond.value}”`;
  return `shows a number ${cond.kind} ${cond.value}`;
}

/** What the condition makes of a text right now, in words for the edit form. */
export function conditionNow(cond, text) {
  if (!cond) return "";
  if (cond.kind === "has" || cond.kind === "lacks") {
    return fold(text).includes(fold(cond.value)) ? "The watched text contains this right now." : "The watched text does not contain this right now.";
  }
  const read = firstNumber(text);
  if (!read) return "Heron finds no number in the watched text right now.";
  return `Heron reads ${read.raw} from the watched text right now.`;
}
