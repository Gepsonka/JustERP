/**
 * ICU message formatting plus locale-aware value formatting (issue 254).
 *
 * Messages use the reference implementation (`intl-messageformat`,
 * BSD-3-Clause): the Python twin
 * (`packages/erp-core/src/erp_core/i18n/messageformat.py`) implements the
 * same subset, and `vectors.json` pins both. Dates, numbers, currency,
 * lists and relative time use the built-in `Intl` formatters with the
 * same option mapping as the Python Babel helpers: bare `{d, date}`
 * means `dateStyle: "medium"` and bare `{t, time}` means
 * `timeStyle: "short"` on both sides (the raw `Intl` default is
 * locale-numeric, which neither side uses).
 */

import { IntlMessageFormat, type Formats } from "intl-messageformat";
import {
  decimalStringFromValue,
  formatCurrencyDecimal,
  formatDecimalString,
  formatPercentScaled,
  roundDecimalString,
} from "../decimal.js";
import { fromLocalInput, isDay, parseMoment, timeZone, withOffsetNote } from "../moments.js";

export type FormatArgs = Record<string, unknown>;

/**
 * Format one ICU pattern; throws on parse errors and missing arguments.
 *
 * Dates travel as ISO strings over JSON (vectors, API payloads), but the
 * reference implementation only accepts `Date` for `{d, date}`/`{t, time}`
 * args — so args the pattern declares as date/time are coerced from ISO
 * strings first. The Python twin accepts both forms too.
 */
export function formatMessage(pattern: string, locale: string, args?: FormatArgs): string {
  const normalized = normalizeDateDefaults(pattern);
  const prepared = { ...(args ?? {}) };
  const dates = dateArgumentNames(normalized);
  for (const name of dates) {
    const value = prepared[name];
    // Shown in the reader's zone, where a day alone must stay that day.
    if (typeof value === "string") {
      prepared[name] = isDay(value)
        ? new Date(fromLocalInput(`${value}T12:00`) ?? value)
        : new Date(value);
    }
  }
  const rendered = new IntlMessageFormat(
    normalized,
    locale,
    dates.length > 0 ? formatsIn(timeZone()) : undefined,
  ).format(prepared);
  if (typeof rendered === "string") return rendered;
  // Rich-text parts never occur (no tags in our subset); join defensively.
  return (rendered as unknown[]).map((part) => String(part)).join("");
}

/** The date and time styles of the message format, in one zone. */
function formatsIn(zone: string): Partial<Formats> {
  const { date, time } = IntlMessageFormat.formats;
  const inZone = (styles: Record<string, Intl.DateTimeFormatOptions>) =>
    Object.fromEntries(
      Object.entries(styles).map(([name, options]) => [name, { ...options, timeZone: zone }]),
    );
  return { date: inZone(date), time: inZone(time) };
}

export type DateStyle = "short" | "medium" | "long" | "full";

/** Format a day, or the day of a moment where the reader is (`dateStyle`). */
export function formatDate(
  value: Date | string,
  locale: string,
  style: DateStyle = "medium",
): string {
  const zone = typeof value === "string" && isDay(value) ? "UTC" : timeZone();
  return new Intl.DateTimeFormat(locale, { dateStyle: style, timeZone: zone }).format(
    toDate(value),
  );
}

/** Format the time of a moment on the reader's clock (`Intl` `timeStyle`). */
export function formatTime(
  value: Date | string,
  locale: string,
  style: DateStyle = "short",
): string {
  const moment = toDate(value);
  return withOffsetNote(
    new Intl.DateTimeFormat(locale, { timeStyle: style, timeZone: timeZone() }).format(moment),
    moment,
  );
}

/** Format a moment on the reader's clock (`dateStyle` + `timeStyle`). */
export function formatDateTime(
  value: Date | string,
  locale: string,
  style: DateStyle = "medium",
): string {
  const moment = toDate(value);
  const text = new Intl.DateTimeFormat(locale, {
    dateStyle: style,
    timeStyle: "short",
    timeZone: timeZone(),
  }).format(moment);
  return withOffsetNote(text, moment);
}

/**
 * Give bare `{d, date}` / `{t, time}` args explicit styles (`medium` /
 * `short`): the reference implementation renders bare types with the raw
 * `Intl` numeric default, while the Python twin renders CLDR medium —
 * pinning the style in the pattern keeps both sides identical. Explicit
 * styles pass through untouched.
 */
function normalizeDateDefaults(pattern: string): string {
  let out = "";
  let index = 0;
  while (index < pattern.length) {
    // eslint-disable-next-line @typescript-eslint/no-non-null-assertion -- index is in bounds (loop bound or a successful regex match)
    const char = pattern[index]!;
    if (char === "'") {
      const quoted = readQuoted(pattern, index);
      out += quoted.text;
      index = quoted.next;
      continue;
    }
    if (char !== "{") {
      out += char;
      index += 1;
      continue;
    }
    const arg = readArgumentHead(pattern, index);
    if (arg === null) {
      out += char;
      index += 1;
      continue;
    }
    out += arg.head;
    index = arg.next;
  }
  return out;
}

/** Quoted run (`''`, `'{'`, `'x…'`); the caller copies it verbatim. */
function readQuoted(pattern: string, index: number): { text: string; next: number } {
  if (pattern.startsWith("''", index)) return { text: "''", next: index + 2 };
  const following = pattern[index + 1];
  if (following === "{" || following === "}" || following === "#") {
    let next = index + 2;
    if (pattern[next] === "'") next += 1;
    return { text: pattern.slice(index, next), next };
  }
  return { text: "'", next: index + 1 };
}

/**
 * Head of a `{name, date[, style]}` / `{name, time[, style]}` argument:
 * returns the head text (with the default style injected when bare) and
 * the offset after the head. Anything else returns null.
 */
function readArgumentHead(pattern: string, index: number): { head: string; next: number } | null {
  const rest = pattern.slice(index);
  const match = /^\{(\s*[\w$.]+\s*,\s*)(date|time)\b/.exec(rest);
  if (match === null) return null;
  const after = rest.slice(match[0].length);
  const spaces = /^\s*/.exec(after)?.[0] ?? "";
  if (after.slice(spaces.length).startsWith("}")) {
    const style = match[2] === "date" ? "medium" : "short";
    return { head: `${match[0]}, ${style}`, next: index + match[0].length };
  }
  return { head: match[0], next: index + match[0].length };
}

/** Names of args the pattern declares as `{name, date…}` or `{name, time…}`. */
function dateArgumentNames(pattern: string): string[] {
  const names: string[] = [];
  const re = /\{(\w[\w$.]*)\s*,\s*(date|time)\b/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(pattern)) !== null) {
    // eslint-disable-next-line @typescript-eslint/no-non-null-assertion -- index is in bounds (loop bound or a successful regex match)
    if (!names.includes(match[1]!)) names.push(match[1]!);
  }
  return names;
}

function toDate(value: Date | string): Date {
  if (value instanceof Date) return value;
  const parsed = parseMoment(value) ?? new Date(value);
  if (Number.isNaN(parsed.getTime())) throw new Error(`cannot format ${value} as a date`);
  return parsed;
}

/**
 * Group-aware decimal. Strings (the API wire form for `numeric`) format
 * exactly without float64; numbers keep the historical `Intl` path.
 */
export function formatNumber(value: number | string, locale: string): string {
  if (typeof value === "string") return formatDecimalString(value, locale);
  return new Intl.NumberFormat(locale).format(value);
}

/**
 * Grouped integer (`{n, number, integer}`). Decimal strings round exactly.
 */
export function formatInteger(value: number | string, locale: string): string {
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (trimmed === "") return "";
    try {
      return formatDecimalString(roundDecimalString(trimmed, 0), locale, {
        maximumFractionDigits: 0,
      });
    } catch {
      return trimmed;
    }
  }
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(value);
}

/**
 * Money amount. Strings format exactly (no float64); numbers keep the
 * historical `Intl` path.
 */
export function formatCurrency(value: number | string, currency: string, locale: string): string {
  if (typeof value === "string") return formatCurrencyDecimal(value, currency, locale);
  const asString = decimalStringFromValue(value);
  if (asString !== null) {
    try {
      return formatCurrencyDecimal(asString, currency, locale);
    } catch {
      // Fall through to Intl for unexpected inputs.
    }
  }
  return new Intl.NumberFormat(locale, { style: "currency", currency }).format(value);
}

/**
 * Percent (scales by 100, like `Intl` `style: "percent"`). Strings scale
 * exactly without float64.
 */
export function formatPercent(value: number | string, locale: string): string {
  if (typeof value === "string") return formatPercentScaled(value, locale);
  return new Intl.NumberFormat(locale, { style: "percent" }).format(value);
}

/** Join names (`Intl.ListFormat(locale, { style, type: "conjunction" })`). */
export function formatList(items: readonly string[], locale: string): string {
  return new Intl.ListFormat(locale, { style: "long", type: "conjunction" }).format([...items]);
}

const RELATIVE_UNITS: readonly { unit: Intl.RelativeTimeFormatUnit; seconds: number }[] = [
  { unit: "year", seconds: 365 * 86400 },
  { unit: "month", seconds: 30 * 86400 },
  { unit: "week", seconds: 7 * 86400 },
  { unit: "day", seconds: 86400 },
  { unit: "hour", seconds: 3600 },
  { unit: "minute", seconds: 60 },
  { unit: "second", seconds: 1 },
];

/** Short relative time (`Intl.RelativeTimeFormat`, largest fitting unit). */
export function formatRelativeTime(value: Date, locale: string, now: Date = new Date()): string {
  const deltaSeconds = Math.round((value.getTime() - now.getTime()) / 1000);
  const past = deltaSeconds < 0;
  const absolute = Math.abs(deltaSeconds);
  for (const { unit, seconds } of RELATIVE_UNITS) {
    if (absolute >= seconds || unit === "second") {
      const count = unit === "second" ? Math.max(absolute, 1) : Math.floor(absolute / seconds);
      return new Intl.RelativeTimeFormat(locale, { numeric: "auto" }).format(
        past ? -count : count,
        unit,
      );
    }
  }
  return "";
}

/**
 * First day of the week (0 = Monday … 6 = Sunday, like the Python helper).
 *
 * A bare language tag (`en`, `ar`) takes the CLDR world default (Monday), as
 * Babel does on the server; only a tag with a region (`en-US`) reads the
 * regional week. Engines with `Intl.Locale#getWeekInfo` would otherwise
 * expand `en` to `en-US` and disagree with the server.
 */
export function firstWeekday(locale: string): number {
  try {
    const withWeek = new Intl.Locale(locale) as unknown as {
      region?: string;
      getWeekInfo?: () => { firstDay?: number } | undefined;
    };
    if (withWeek.region === undefined) return 0;
    const info = withWeek.getWeekInfo?.();
    return ((info?.firstDay ?? 1) + 6) % 7;
  } catch {
    return 0;
  }
}
