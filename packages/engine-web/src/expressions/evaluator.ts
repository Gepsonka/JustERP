/**
 * Evaluator for the safe expression language (GRAMMAR.md §§3-10).
 *
 * `evaluateExpression` parses source text and walks the AST against a context
 * of plain data (`doc`, `user`, `today`). All cross-language semantics live
 * here and in the Python mirror (`erp_core/expressions/evaluator.py`):
 *
 * - missing keys and traversal through scalars yield `null` (never an error);
 * - `==`/`!=` are strict by type (`true == 1` is `false`), decimals compare by
 *   exact numeric value, lists element-wise, records never equal;
 * - ordering (`<`/`<=`/`>`/`>=`) is defined for decimals, strings, and dates
 *   only — everything else is `false`, never an error;
 * - `and`/`or`/`not` use truthiness (§9) and short-circuit.
 */

import {
  compareDecimals,
  decimalFromNumber,
  decimalToString,
  negateDecimal,
  type DecimalValue,
} from "./decimal.js";
import { ExpressionEvalError } from "./errors.js";
import { parseExpression, type ComparisonOp, type ExpressionNode } from "./parser.js";

export type ExprValue =
  | null
  | boolean
  | DecimalValue
  | string
  | { kind: "date"; iso: string }
  | ExprValue[]
  | Map<string, ExprValue>;

export interface ExpressionContext {
  readonly doc?: unknown;
  readonly user?: unknown;
  readonly today?: unknown;
}

export type TaggedValue =
  | { type: "null" }
  | { type: "boolean"; value: boolean }
  | { type: "decimal"; value: string }
  | { type: "string"; value: string }
  | { type: "date"; value: string }
  | { type: "list"; value: TaggedValue[] };

const DATE_PATTERN = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/;
const MAX_CONTEXT_DEPTH = 100;
const ZERO: DecimalValue = { neg: false, int: "0", frac: "" };

export function isDecimalValue(value: ExprValue): value is DecimalValue {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    !(value instanceof Map) &&
    "neg" in value &&
    "int" in value &&
    "frac" in value
  );
}

export function isDateValue(value: ExprValue): value is { kind: "date"; iso: string } {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    !(value instanceof Map) &&
    (value as { kind?: unknown }).kind === "date" &&
    typeof (value as { iso?: unknown }).iso === "string"
  );
}

export function evaluateExpression(
  expression: string,
  context?: ExpressionContext | null,
): ExprValue {
  return new Evaluator(buildScope(context)).run(parseExpression(expression));
}

/** Truthiness used by `and`/`or`/`not` and by hosts (GRAMMAR.md §9). */
export function isTruthy(value: ExprValue): boolean {
  if (value === null) return false;
  if (typeof value === "boolean") return value;
  if (isDecimalValue(value)) return compareDecimals(value, ZERO) !== 0;
  if (typeof value === "string") return value.length > 0;
  if (isDateValue(value)) return true;
  if (Array.isArray(value)) return value.length > 0;
  return true; // records are always truthy
}

/** Encode `value` as JSON-compatible `{type, value}` for vector comparison. */
export function toTagged(value: ExprValue): TaggedValue {
  if (value === null) return { type: "null" };
  if (typeof value === "boolean") return { type: "boolean", value };
  if (isDecimalValue(value)) return { type: "decimal", value: decimalToString(value) };
  if (typeof value === "string") return { type: "string", value };
  if (isDateValue(value)) return { type: "date", value: value.iso };
  if (Array.isArray(value)) return { type: "list", value: value.map(toTagged) };
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  throw new Error(`records cannot be encoded as tagged values: ${String(value)}`);
}

interface Scope {
  readonly doc: Map<string, ExprValue>;
  readonly user: Map<string, ExprValue>;
  readonly today: string;
}

function buildScope(context: ExpressionContext | null | undefined): Scope {
  const raw = context ?? {};
  const doc = toRecord(raw.doc ?? {}, "'doc'", 0);
  const user = toRecord(raw.user ?? {}, "'user'", 0);
  return { doc, user, today: resolveToday(raw.today) };
}

function resolveToday(raw: unknown): string {
  if (raw === undefined || raw === null) return systemToday();
  if (typeof raw === "string") return parseDateIso(raw, null);
  if (raw instanceof Date) {
    if (Number.isNaN(raw.getTime())) {
      throw new ExpressionEvalError("context 'today' must be a valid date", { position: null });
    }
    return toIso(raw.getUTCFullYear(), raw.getUTCMonth() + 1, raw.getUTCDate());
  }
  throw new ExpressionEvalError("context 'today' must be a YYYY-MM-DD string or a date", {
    position: null,
  });
}

function systemToday(): string {
  const now = new Date();
  return toIso(now.getUTCFullYear(), now.getUTCMonth() + 1, now.getUTCDate());
}

function toIso(year: number, month: number, day: number): string {
  return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

function toRecord(data: unknown, what: string, depth: number): Map<string, ExprValue> {
  if (typeof data !== "object" || data === null || Array.isArray(data) || data instanceof Date) {
    throw new ExpressionEvalError(`context ${what} must be a record`, { position: null });
  }
  const record = new Map<string, ExprValue>();
  for (const [key, item] of Object.entries(data)) {
    record.set(key, toValue(item, depth + 1));
  }
  return record;
}

/** Convert caller-supplied context data to expression values (never coerce strings). */
function toValue(data: unknown, depth: number): ExprValue {
  if (depth > MAX_CONTEXT_DEPTH) {
    throw new ExpressionEvalError("context data is nested too deeply", { position: null });
  }
  if (data === null || data === undefined) return null;
  if (typeof data === "string" || typeof data === "boolean") return data;
  if (typeof data === "number") {
    try {
      return decimalFromNumber(data);
    } catch {
      throw new ExpressionEvalError(`unsupported context value ${String(data)}`, {
        position: null,
      });
    }
  }
  if (data instanceof Date) {
    if (Number.isNaN(data.getTime())) {
      throw new ExpressionEvalError("context dates must be valid dates", { position: null });
    }
    return {
      kind: "date",
      iso: toIso(data.getUTCFullYear(), data.getUTCMonth() + 1, data.getUTCDate()),
    };
  }
  if (Array.isArray(data)) return data.map((item) => toValue(item, depth + 1));
  if (typeof data === "object") {
    const proto: unknown = Object.getPrototypeOf(data);
    if (proto !== Object.prototype && proto !== null) {
      throw new ExpressionEvalError("unsupported context value", { position: null });
    }
    const record = new Map<string, ExprValue>();
    for (const [key, item] of Object.entries(data)) {
      record.set(key, toValue(item, depth + 1));
    }
    return record;
  }
  throw new ExpressionEvalError("unsupported context value", { position: null });
}

function parseDateIso(text: string, position: number | null): string {
  const match = DATE_PATTERN.exec(text);
  if (match === null) {
    throw new ExpressionEvalError(`invalid date '${text}'; expected YYYY-MM-DD`, { position });
  }
  const year = Number.parseInt(match[1] as string, 10);
  const month = Number.parseInt(match[2] as string, 10);
  const day = Number.parseInt(match[3] as string, 10);
  if (month < 1 || month > 12 || day < 1 || day > daysInMonth(year, month)) {
    throw new ExpressionEvalError(`invalid calendar date '${text}'`, { position });
  }
  return toIso(year, month, day);
}

function daysInMonth(year: number, month: number): number {
  if (month === 2) return year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0) ? 29 : 28;
  return month === 4 || month === 6 || month === 9 || month === 11 ? 30 : 31;
}

class Evaluator {
  constructor(private readonly scope: Scope) {}

  run(node: ExpressionNode): ExprValue {
    return this.eval(node);
  }

  private eval(node: ExpressionNode): ExprValue {
    switch (node.kind) {
      case "literal":
        return node.value;
      case "list":
        return node.items.map((item) => this.eval(item));
      case "path":
        return this.evalPath(node.segments, node.position);
      case "unary":
        return this.evalUnary(node.op, node.operand, node.position);
      case "binary":
        return this.evalBinary(node.op, node.left, node.right);
      case "compare":
        return this.evalCompare(node.op, node.left, node.right);
      case "in":
        return this.evalIn(node.left, node.right, node.position);
      case "call":
        return this.evalCall(node.name, node.args, node.position);
    }
  }

  private evalPath(segments: string[], position: number): ExprValue {
    const root = segments[0] as string;
    let current: ExprValue;
    if (root === "doc") current = this.scope.doc;
    else if (root === "user") current = this.scope.user;
    else if (root === "today") current = { kind: "date", iso: this.scope.today };
    else throw new ExpressionEvalError(`unknown name '${root}'`, { position });
    for (const segment of segments.slice(1)) {
      if (!(current instanceof Map)) return null;
      const next = current.get(segment);
      if (next === undefined) return null;
      current = next;
    }
    return current;
  }

  private evalUnary(op: "-" | "not", operand: ExpressionNode, position: number): ExprValue {
    const value = this.eval(operand);
    if (op === "not") return !isTruthy(value);
    if (isDecimalValue(value)) return negateDecimal(value);
    throw new ExpressionEvalError(`unary '-' needs a number, got ${kindOf(value)}`, { position });
  }

  private evalBinary(op: "and" | "or", left: ExpressionNode, right: ExpressionNode): boolean {
    const leftValue = this.eval(left);
    if (op === "and") return isTruthy(leftValue) && isTruthy(this.eval(right));
    return isTruthy(leftValue) || isTruthy(this.eval(right));
  }

  private evalCompare(
    op: ComparisonOp,
    leftNode: ExpressionNode,
    rightNode: ExpressionNode,
  ): boolean {
    const left = this.eval(leftNode);
    const right = this.eval(rightNode);
    if (op === "==") return equals(left, right);
    if (op === "!=") return !equals(left, right);
    return order(op, left, right);
  }

  private evalIn(leftNode: ExpressionNode, rightNode: ExpressionNode, position: number): boolean {
    const left = this.eval(leftNode);
    const right = this.eval(rightNode);
    if (!Array.isArray(right)) {
      throw new ExpressionEvalError(`'in' needs a list on the right, got ${kindOf(right)}`, {
        position,
      });
    }
    return right.some((item) => equals(left, item));
  }

  private evalCall(name: string, args: ExpressionNode[], position: number): ExprValue {
    const values = args.map((arg) => this.eval(arg));
    if (name === "len") return fnLen(values, position);
    if (name === "lower" || name === "upper") return fnCase(name, values, position);
    if (name === "today") return fnToday(values, this.scope.today, position);
    if (name === "date") return fnDate(values, position);
    if (name === "contains") return fnContains(values, position);
    throw new ExpressionEvalError(`unknown function '${name}'`, { position });
  }
}

/** Strict equality: same type compares, mismatched types (and records) do not. */
function equals(left: ExprValue, right: ExprValue): boolean {
  if (left === null || right === null) return left === null && right === null;
  if (typeof left === "boolean" || typeof right === "boolean") {
    return typeof left === "boolean" && typeof right === "boolean" && left === right;
  }
  if (isDecimalValue(left) && isDecimalValue(right)) return compareDecimals(left, right) === 0;
  if (typeof left === "string" && typeof right === "string") return left === right;
  if (isDateValue(left) && isDateValue(right)) return left.iso === right.iso;
  if (Array.isArray(left) && Array.isArray(right)) {
    return (
      left.length === right.length && left.every((item, i) => equals(item, right[i] as ExprValue))
    );
  }
  return false;
}

/** Ordering for decimals, strings (code points), and dates; `false` otherwise. */
function order(op: ComparisonOp, left: ExprValue, right: ExprValue): boolean {
  if (isDecimalValue(left) && isDecimalValue(right))
    return applyOrder(op, compareDecimals(left, right));
  if (typeof left === "string" && typeof right === "string") {
    return applyOrder(op, compareCodePoints(left, right));
  }
  if (isDateValue(left) && isDateValue(right)) {
    return applyOrder(op, left.iso < right.iso ? -1 : left.iso > right.iso ? 1 : 0);
  }
  return false;
}

function applyOrder(op: ComparisonOp, cmp: -1 | 0 | 1): boolean {
  switch (op) {
    case "<":
      return cmp < 0;
    case "<=":
      return cmp <= 0;
    case ">":
      return cmp > 0;
    case ">=":
      return cmp >= 0;
    case "==":
    case "!=":
      throw new Error("unreachable ordering operator");
  }
}

/** Compare strings by Unicode code point (GRAMMAR.md §6), not UTF-16 units. */
function compareCodePoints(left: string, right: string): -1 | 0 | 1 {
  const leftPoints = Array.from(left);
  const rightPoints = Array.from(right);
  const length = Math.min(leftPoints.length, rightPoints.length);
  for (let i = 0; i < length; i += 1) {
    const a = leftPoints[i] as string;
    const b = rightPoints[i] as string;
    if (a !== b) return a < b ? -1 : 1;
  }
  if (leftPoints.length !== rightPoints.length)
    return leftPoints.length < rightPoints.length ? -1 : 1;
  return 0;
}

function kindOf(value: ExprValue): string {
  if (value === null) return "null";
  if (typeof value === "boolean") return "boolean";
  if (isDecimalValue(value)) return "number";
  if (typeof value === "string") return "string";
  if (isDateValue(value)) return "date";
  if (Array.isArray(value)) return "list";
  return "record";
}

function fnLen(args: ExprValue[], position: number): DecimalValue {
  if (args.length !== 1) {
    throw new ExpressionEvalError(`len() takes 1 argument, got ${args.length}`, { position });
  }
  const target = args[0] as ExprValue;
  if (target === null) return { ...ZERO };
  if (typeof target === "string") {
    const length = Array.from(target).length;
    return decimalFromNumber(length);
  }
  if (Array.isArray(target)) return decimalFromNumber(target.length);
  throw new ExpressionEvalError(`len() needs a string or list, got ${kindOf(target)}`, {
    position,
  });
}

function fnCase(name: "lower" | "upper", args: ExprValue[], position: number): string | null {
  if (args.length !== 1) {
    throw new ExpressionEvalError(`${name}() takes 1 argument, got ${args.length}`, { position });
  }
  const target = args[0] as ExprValue;
  if (target === null) return null;
  if (typeof target === "string")
    return name === "lower" ? target.toLowerCase() : target.toUpperCase();
  throw new ExpressionEvalError(`${name}() needs a string, got ${kindOf(target)}`, { position });
}

function fnToday(
  args: ExprValue[],
  today: string,
  position: number,
): { kind: "date"; iso: string } {
  if (args.length > 0) {
    throw new ExpressionEvalError(`today() takes no arguments, got ${args.length}`, { position });
  }
  return { kind: "date", iso: today };
}

function fnDate(args: ExprValue[], position: number): { kind: "date"; iso: string } {
  if (args.length !== 1) {
    throw new ExpressionEvalError(`date() takes 1 argument, got ${args.length}`, { position });
  }
  const target = args[0] as ExprValue;
  if (isDateValue(target)) return target;
  if (typeof target === "string") return { kind: "date", iso: parseDateIso(target, position) };
  throw new ExpressionEvalError(`date() needs a YYYY-MM-DD string, got ${kindOf(target)}`, {
    position,
  });
}

function fnContains(args: ExprValue[], position: number): boolean {
  if (args.length !== 2) {
    throw new ExpressionEvalError(`contains() takes 2 arguments, got ${args.length}`, { position });
  }
  const [haystack, needle] = args as [ExprValue, ExprValue];
  if (haystack === null) return false;
  if (typeof haystack === "string") {
    if (needle === null) return false;
    if (typeof needle !== "string") {
      throw new ExpressionEvalError(
        `contains() on a string needs a string needle, got ${kindOf(needle)}`,
        { position },
      );
    }
    return haystack.includes(needle);
  }
  if (Array.isArray(haystack)) return haystack.some((item) => equals(item, needle));
  throw new ExpressionEvalError(`contains() needs a string or list, got ${kindOf(haystack)}`, {
    position,
  });
}
