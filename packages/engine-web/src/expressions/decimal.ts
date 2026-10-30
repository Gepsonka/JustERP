/**
 * Exact decimal values without floating point (`GRAMMAR.md` §8).
 *
 * A decimal is stored normalized: no leading zeros in `int` (at least one
 * digit), no trailing zeros in `frac`, and zero of any scale (including
 * `-0.00`) canonicalized to `{ neg: false, int: "0", frac: "" }`. Comparison
 * is purely lexicographic on digit strings, so `1.0 == 1.00`, `1e3 == 1000`,
 * and magnitudes beyond float64 all compare exactly, identically to Python's
 * `Decimal`.
 */

export interface DecimalValue {
  readonly neg: boolean;
  readonly int: string;
  readonly frac: string;
}

const DECIMAL_PATTERN = /^([+-]?)([0-9]+)(?:\.([0-9]+))?(?:[eE]([+-]?[0-9]+))?$/;

export function parseDecimal(text: string): DecimalValue {
  const match = DECIMAL_PATTERN.exec(text);
  if (match === null) {
    throw new Error(`invalid decimal literal: ${JSON.stringify(text)}`);
  }
  const sign = match[1] ?? "";
  const intPart = match[2] ?? "";
  const fracPart = match[3] ?? "";
  const exp = match[4] === undefined ? 0 : Number.parseInt(match[4], 10);
  if (!Number.isSafeInteger(exp)) {
    throw new Error(`decimal exponent out of range: ${JSON.stringify(text)}`);
  }
  const digits = intPart + fracPart;
  const point = intPart.length + exp;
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
  frac = frac.replace(/0+$/, "");
  if (/^0*$/.test(int) && frac === "") {
    return { neg: false, int: "0", frac: "" };
  }
  return { neg: sign === "-", int, frac };
}

/** Parse a runtime number exactly (integers and short decimals round-trip). */
export function decimalFromNumber(value: number): DecimalValue {
  if (!Number.isFinite(value)) {
    throw new Error(`non-finite numbers are not allowed in expression contexts: ${value}`);
  }
  return parseDecimal(String(value));
}

/** -1, 0, or 1 by exact numeric value. */
export function compareDecimals(left: DecimalValue, right: DecimalValue): -1 | 0 | 1 {
  if (left.neg !== right.neg) {
    return left.neg ? -1 : 1;
  }
  const magnitude = compareMagnitude(left, right);
  return left.neg ? (magnitude === 0 ? 0 : magnitude === 1 ? -1 : 1) : magnitude;
}

function compareMagnitude(left: DecimalValue, right: DecimalValue): -1 | 0 | 1 {
  if (left.int.length !== right.int.length) {
    return left.int.length < right.int.length ? -1 : 1;
  }
  if (left.int !== right.int) {
    return left.int < right.int ? -1 : 1;
  }
  const length = Math.max(left.frac.length, right.frac.length);
  const leftFrac = left.frac.padEnd(length, "0");
  const rightFrac = right.frac.padEnd(length, "0");
  if (leftFrac !== rightFrac) {
    return leftFrac < rightFrac ? -1 : 1;
  }
  return 0;
}

/** Canonical text form: `-` + int + optional `.frac` (no exponent, no padding). */
export function decimalToString(value: DecimalValue): string {
  return `${value.neg ? "-" : ""}${value.int}${value.frac === "" ? "" : `.${value.frac}`}`;
}

/** Negate a decimal (unary minus). */
export function negateDecimal(value: DecimalValue): DecimalValue {
  if (value.int === "0" && value.frac === "") {
    return value;
  }
  return { neg: !value.neg, int: value.int, frac: value.frac };
}
