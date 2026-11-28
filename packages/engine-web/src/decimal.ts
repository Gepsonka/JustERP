/**
 * Exact decimal helpers for the metadata-driven form (issue #286).
 *
 * Money is `numeric` on the wire as strings (`ARCHITECTURE.md` §20):
 * the API serializes `Decimal` via `str` (`"42.98"`, never a JS float),
 * and the form must accept that string form, validate it as an exact
 * decimal, and send strings back. Nothing here routes through `Number`
 * or float64 — grouping, locale parsing and precision rounding all work
 * on digit strings, so `"12345678901234567890.12"` round-trips exactly.
 */

import currencyOverrides from "../../erp-core/src/erp_core/i18n/currency_places.json";
import { decimalFromNumber, decimalToString, parseDecimal } from "./expressions/decimal.js";

/** True when `text` parses as an exact decimal (no grouping, `.` decimal). */
export function isValidDecimalText(text: string): boolean {
  try {
    parseDecimal(text);
    return true;
  } catch {
    return false;
  }
}

/**
 * Exact string for an API/form value, or `null` when empty.
 *
 * Strings pass through trimmed (preserving trailing zeros like `"19.00"`,
 * so an API read round-trips unchanged); finite numbers convert through
 * the exact `decimalFromNumber` path for backwards compatibility with
 * fixtures that still carry numbers. Anything else (including malformed
 * strings) is `null`, matching the cleared-widget convention.
 */
export function decimalStringFromValue(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (trimmed === "") return null;
    try {
      parseDecimal(trimmed);
      return trimmed;
    } catch {
      return null;
    }
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return null;
    try {
      return decimalToString(decimalFromNumber(value));
    } catch {
      return null;
    }
  }
  return null;
}

/** Group/decimal separators for a locale, via `formatToParts`. */
export function getDecimalSeparators(locale?: string): { group: string; decimal: string } {
  try {
    const parts = new Intl.NumberFormat(locale, { useGrouping: true }).formatToParts(1111.1);
    let group = ",";
    let decimal = ".";
    for (const part of parts) {
      if (part.type === "group") group = part.value;
      if (part.type === "decimal") decimal = part.value;
    }
    return { group, decimal };
  } catch {
    return { group: ",", decimal: "." };
  }
}

/**
 * Locale-aware user input to an exact decimal string, or `null` when the
 * field is cleared or unparseable. Strips grouping, maps the locale
 * decimal separator to `.`, then validates with `parseDecimal`.
 * Exponent inputs normalize through `decimalToString`; plain mantissas
 * keep their trailing zeros so `"19.00"` stays `"19.00"`.
 */
export function parseDecimalInput(text: string, locale?: string): string | null {
  const trimmed = text.trim();
  if (trimmed === "") return null;
  const { group, decimal } = getDecimalSeparators(locale);
  // Strip spaces/underscores/apostrophes first (narrow NBSP included),
  // then grouping, then map the locale decimal to `.`.
  let cleaned = trimmed.replace(/[\s_'\u00a0\u202f]/g, "");
  if (group !== "") cleaned = cleaned.split(group).join("");
  if (decimal !== ".") cleaned = cleaned.split(decimal).join(".");
  if (cleaned === "" || cleaned === "+" || cleaned === "-") return null;
  try {
    if (/[eE]/.test(cleaned)) return decimalToString(parseDecimal(cleaned));
    parseDecimal(cleaned);
    return cleaned;
  } catch {
    return null;
  }
}

/** Round an exact decimal string to `precision` places (half up on magnitude). */
export function roundDecimalString(value: string, precision: number): string {
  const parsed = parseDecimal(value);
  const sign = parsed.neg ? "-" : "";
  if (parsed.frac.length <= precision) {
    const frac = parsed.frac.padEnd(precision, "0");
    return precision === 0 ? `${sign}${parsed.int}` : `${sign}${parsed.int}.${frac}`;
  }
  if (precision === 0) {
    const roundUp = (parsed.frac[0] ?? "0") >= "5";
    if (!roundUp) return `${sign}${parsed.int}`;
    return `${sign}${incrementIntString(parsed.int)}`;
  }
  const kept = parsed.frac.slice(0, precision);
  const next = parsed.frac[precision] ?? "0";
  if (next < "5") return `${sign}${parsed.int}.${kept}`;
  const bumped = incrementDigitString(kept);
  if (bumped === null) {
    // Fraction rolled over (e.g. `.995` at precision 2): carry into int.
    const frac = "0".repeat(precision);
    return `${sign}${incrementIntString(parsed.int)}.${frac}`;
  }
  return `${sign}${parsed.int}.${bumped}`;
}

function incrementIntString(int: string): string {
  const digits = int.split("");
  let carry = 1;
  for (let i = digits.length - 1; i >= 0; i -= 1) {
    const sum = Number(digits[i]) + carry;
    digits[i] = String(sum % 10);
    carry = Math.floor(sum / 10);
    if (carry === 0) break;
  }
  if (carry > 0) digits.unshift(String(carry));
  return digits.join("").replace(/^0+(?=\d)/, "") || "0";
}

/** Increment a pure-digit string, or `null` on full rollover (`"999"`). */
function incrementDigitString(digits: string): string | null {
  const chars = digits.split("");
  let carry = 1;
  for (let i = chars.length - 1; i >= 0; i -= 1) {
    const sum = Number(chars[i]) + carry;
    chars[i] = String(sum % 10);
    carry = Math.floor(sum / 10);
    if (carry === 0) return chars.join("");
  }
  return null;
}

/**
 * Exact currency display without float64: groups the integer part and
 * wraps it with the locale currency affixes from `formatToParts(0)`.
 * When `precision` is omitted, whole amounts show CLDR display places
 * (HUF 0) while fractional amounts keep the currency's storage places
 * (HUF 2), so stored fillér are never hidden.
 */
export function formatCurrencyDecimal(
  value: string | number,
  currency: string,
  locale?: string,
  precision?: number,
): string {
  const raw = typeof value === "number" ? decimalStringFromValue(value) : value.trim();
  if (raw === null || raw === "") return "";
  let text: string;
  try {
    text = /[eE]/.test(raw) ? decimalToString(parseDecimal(raw)) : raw;
    parseDecimal(text);
  } catch {
    return String(value);
  }
  const negative = text.startsWith("-");
  const magnitude = negative ? text.slice(1) : text;
  const places = precision ?? currencyValueFractionDigits(magnitude, currency, locale);
  const rounded = roundDecimalString(magnitude, places);
  const numberPart = formatDecimalString(rounded, locale, {
    minimumFractionDigits: places,
    maximumFractionDigits: places,
  });
  const { prefix, suffix } = currencyAffixes(locale, currency, places);
  return `${negative ? "-" : ""}${prefix}${numberPart}${suffix}`;
}

/** CLDR's display scale for a currency (`HUF` -> 0, `KWD` -> 3). */
export function currencyFractionDigits(currency: string, locale?: string): number {
  try {
    const resolved = new Intl.NumberFormat(locale, {
      style: "currency",
      currency: currency.toUpperCase(),
    }).resolvedOptions();
    const digits = resolved.maximumFractionDigits;
    return typeof digits === "number" && Number.isInteger(digits) && digits >= 0 ? digits : 2;
  } catch {
    return 2;
  }
}

/**
 * Storage scale used when a value carries fillér/fils. HUF is the one ISO
 * currency whose CLDR display scale (0) differs from its stored minor units
 * (2); every other currency uses Intl's own scale.
 */
export function currencyStorageFractionDigits(currency: string, locale?: string): number {
  const code = currency.toUpperCase();
  const override = (currencyOverrides as Record<string, { storage?: number }>)[code]?.storage;
  return override ?? currencyFractionDigits(code, locale);
}

/** Digits a money value should show: display for whole amounts, storage for fractions. */
export function currencyValueFractionDigits(
  value: string,
  currency: string,
  locale?: string,
): number {
  const parsed = parseDecimal(value);
  const fractional = parsed.frac.replace(/0+$/, "") !== "";
  return fractional
    ? currencyStorageFractionDigits(currency, locale)
    : currencyFractionDigits(currency, locale);
}

function currencyAffixes(
  locale: string | undefined,
  currency: string,
  precision: number,
): { prefix: string; suffix: string } {
  try {
    const parts = new Intl.NumberFormat(locale, {
      style: "currency",
      currency,
      minimumFractionDigits: precision,
      maximumFractionDigits: precision,
    }).formatToParts(0);
    let prefix = "";
    let suffix = "";
    let seenNumber = false;
    for (const part of parts) {
      if (
        part.type === "integer" ||
        part.type === "group" ||
        part.type === "decimal" ||
        part.type === "fraction"
      ) {
        seenNumber = true;
        continue;
      }
      if (part.type === "minusSign") continue;
      if (!seenNumber) prefix += part.value;
      else suffix += part.value;
    }
    return { prefix, suffix };
  } catch {
    return { prefix: `${currency} `, suffix: "" };
  }
}

/** Multiply an exact decimal string by 100 (percent scaling) without float. */
export function scalePercentString(value: string): string {
  const parsed = parseDecimal(value);
  const digits = parsed.int + parsed.frac;
  const point = parsed.int.length + 2;
  let int: string;
  let frac: string;
  if (point >= digits.length) {
    int = digits + "0".repeat(point - digits.length);
    frac = "";
  } else if (point <= 0) {
    int = "0";
    frac = "0".repeat(-point) + digits;
  } else {
    int = digits.slice(0, point);
    frac = digits.slice(point);
  }
  int = int.replace(/^0+(?=\d)/, "");
  if (/^0*$/.test(int) && frac === "") return "0";
  const sign = parsed.neg ? "-" : "";
  return frac === "" ? `${sign}${int}` : `${sign}${int}.${frac}`;
}

/**
 * Exact engine-style percent (`0.25` -> locale `25%`): scales by 100
 * exactly, then wraps with the locale percent affixes.
 */
export function formatPercentScaled(value: string | number, locale?: string): string {
  const raw = typeof value === "number" ? decimalStringFromValue(value) : value.trim();
  if (raw === null || raw === "") return "";
  try {
    const scaled = /[eE]/.test(raw)
      ? scalePercentString(decimalToString(parseDecimal(raw)))
      : scalePercentString(raw);
    parseDecimal(scaled);
    const negative = scaled.startsWith("-");
    const magnitude = negative ? scaled.slice(1) : scaled;
    const numberPart = formatDecimalString(magnitude, locale);
    const { prefix, suffix } = percentAffixes(locale);
    return `${negative ? "-" : ""}${prefix}${numberPart}${suffix}`;
  } catch {
    return String(value);
  }
}

/**
 * Percent display for a value already expressed in percent units
 * (the API's 0-100 values): groups exactly and wraps the locale's percent
 * affixes without scaling (`19` -> `19%` in English, `19 %` in German).
 */
export function formatPercentValue(
  value: string | number,
  locale?: string,
  options?: { minimumFractionDigits?: number; maximumFractionDigits?: number },
): string {
  const raw = typeof value === "number" ? decimalStringFromValue(value) : value.trim();
  if (raw === null || raw === "") return "";
  try {
    parseDecimal(raw);
  } catch {
    return String(value);
  }
  const negative = raw.startsWith("-");
  const magnitude = negative ? raw.slice(1) : raw;
  const numberPart = formatDecimalString(magnitude, locale, options);
  const { prefix, suffix } = percentAffixes(locale);
  return `${negative ? "-" : ""}${prefix}${numberPart}${suffix}`;
}

function percentAffixes(locale: string | undefined): { prefix: string; suffix: string } {
  try {
    const parts = new Intl.NumberFormat(locale, { style: "percent" }).formatToParts(0.25);
    let prefix = "";
    let suffix = "";
    let seenNumber = false;
    for (const part of parts) {
      if (
        part.type === "integer" ||
        part.type === "group" ||
        part.type === "decimal" ||
        part.type === "fraction"
      ) {
        seenNumber = true;
        continue;
      }
      if (part.type === "minusSign") continue;
      if (!seenNumber) prefix += part.value;
      else suffix += part.value;
    }
    return { prefix, suffix };
  } catch {
    return { prefix: "", suffix: "%" };
  }
}

/**
 * Group an integer digit string per locale (spaces, commas, dots).
 * Falls back to `,` grouping of three when the locale lookup fails.
 */
export function groupIntString(int: string, locale?: string): string {
  const { group } = getDecimalSeparators(locale);
  const sep = group === "" ? "," : group;
  const negative = int.startsWith("-");
  const digits = negative ? int.slice(1) : int;
  const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, sep);
  return negative ? `-${grouped}` : grouped;
}

/**
 * Exact locale display for a decimal string/number: groups the integer
 * part, keeps the fraction exact, and rounds only when `maxFraction`
 * is set. Never routes through float64.
 */
export function formatDecimalString(
  value: string | number,
  locale?: string,
  options?: { minimumFractionDigits?: number; maximumFractionDigits?: number },
): string {
  const raw = typeof value === "number" ? decimalStringFromValue(value) : value.trim();
  if (raw === null || raw === "") return "";
  let text: string;
  try {
    // Normalize exponent inputs; keep plain mantissas verbatim.
    text = /[eE]/.test(raw) ? decimalToString(parseDecimal(raw)) : raw;
    parseDecimal(text);
  } catch {
    return String(value);
  }
  const max = options?.maximumFractionDigits;
  const min = options?.minimumFractionDigits;
  if (max !== undefined) {
    const parsed = parseDecimal(text);
    if (parsed.frac.length > max) text = roundDecimalString(text, max);
    else if (min !== undefined && parsed.frac.length < min) text = roundDecimalString(text, max);
    else if (min !== undefined) {
      // Pad without rounding when already within max.
      const neg = text.startsWith("-");
      const body = neg ? text.slice(1) : text;
      const [int, frac = ""] = body.split(".");
      text = `${neg ? "-" : ""}${int}.${frac.padEnd(min, "0")}`;
      if (min === 0 && frac === "") text = `${neg ? "-" : ""}${int}`;
    }
    // When only max is set and the fraction is shorter, keep it as-is.
  } else if (min !== undefined) {
    const neg = text.startsWith("-");
    const body = neg ? text.slice(1) : text;
    const [int, frac = ""] = body.split(".");
    if (frac.length < min) {
      text =
        min === 0 ? `${neg ? "-" : ""}${int}` : `${neg ? "-" : ""}${int}.${frac.padEnd(min, "0")}`;
    }
  }
  const neg = text.startsWith("-");
  const body = neg ? text.slice(1) : text;
  const [intPart, fracPart] = body.split(".");
  const { decimal } = getDecimalSeparators(locale);
  const grouped = groupIntString(intPart ?? "0", locale);
  const prefix = neg ? "-" : "";
  if (fracPart === undefined) return `${prefix}${grouped}`;
  return `${prefix}${grouped}${decimal}${fracPart}`;
}
