import { describe, expect, it } from "vitest";
import {
  evaluateExpression,
  ExpressionError,
  ExpressionEvalError,
  ExpressionSyntaxError,
  isTruthy,
  MAX_DEPTH,
  MAX_EXPRESSION_LENGTH,
  MAX_LIST_ITEMS,
  parseExpression,
  toTagged,
  type ExprValue,
} from "../src/expressions/index.js";

describe("parseExpression", () => {
  it("parses a decimal literal exactly", () => {
    expect(parseExpression("1000.50")).toEqual({
      kind: "literal",
      value: { neg: false, int: "1000", frac: "5" },
      position: 0,
    });
  });

  it("parses a dotted path into segments", () => {
    expect(parseExpression("doc.customer.tier")).toEqual({
      kind: "path",
      segments: ["doc", "customer", "tier"],
      position: 0,
    });
  });

  it("parses a call into a name plus args", () => {
    const node = parseExpression("contains(doc.status, 'Bill')");
    expect(node).toEqual({
      kind: "call",
      name: "contains",
      args: [
        { kind: "path", segments: ["doc", "status"], position: 9 },
        { kind: "literal", value: "Bill", position: 21 },
      ],
      position: 0,
    });
  });

  it("binds and tighter than or", () => {
    const node = parseExpression("true or true and false");
    expect(node.kind).toBe("binary");
    if (node.kind === "binary") {
      expect(node.op).toBe("or");
      expect(node.right).toMatchObject({ kind: "binary", op: "and" });
    }
  });

  it("binds not looser than ==", () => {
    expect(evaluateExpression("not true == false", {})).toBe(true);
  });

  it("reports the offset of a bad character", () => {
    try {
      parseExpression("1 @ 2");
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ExpressionSyntaxError);
      expect((error as ExpressionSyntaxError).position).toBe(2);
    }
  });

  it("reports an unterminated string at the quote", () => {
    try {
      parseExpression("   'abc");
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ExpressionSyntaxError);
      expect((error as ExpressionSyntaxError).position).toBe(3);
    }
  });

  it("reports unexpected end at the input length", () => {
    try {
      parseExpression("(1 == 1");
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ExpressionSyntaxError);
      expect((error as ExpressionSyntaxError).position).toBe("(1 == 1".length);
    }
  });

  it("reports eval errors at the failing call", () => {
    try {
      evaluateExpression("1 == 1 and frobnicate(1) == 1", {});
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ExpressionEvalError);
      expect((error as ExpressionEvalError).position).toBe("1 == 1 and ".length);
    }
  });
});

describe("limits", () => {
  it("parses an expression at exactly the length limit", () => {
    const expression = `'${"a".repeat(MAX_EXPRESSION_LENGTH - 2)}'`;
    expect(expression).toHaveLength(MAX_EXPRESSION_LENGTH);
    expect(evaluateExpression(expression, {})).toBe("a".repeat(MAX_EXPRESSION_LENGTH - 2));
  });

  it("rejects an over-length expression at offset zero", () => {
    try {
      evaluateExpression(`'${"a".repeat(MAX_EXPRESSION_LENGTH - 1)}'`, {});
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ExpressionSyntaxError);
      expect((error as ExpressionSyntaxError).position).toBe(0);
    }
  });

  it.each([MAX_DEPTH - 1, MAX_DEPTH])("parses nesting depth %i", (nesting) => {
    expect(evaluateExpression(`${"(".repeat(nesting)}1${")".repeat(nesting)}`, {})).toEqual({
      neg: false,
      int: "1",
      frac: "",
    });
  });

  it("rejects one level past the depth limit", () => {
    expect(() =>
      parseExpression(`${"(".repeat(MAX_DEPTH + 1)}1${")".repeat(MAX_DEPTH + 1)}`),
    ).toThrow(ExpressionSyntaxError);
  });

  it("parses a list at exactly the item limit", () => {
    expect(evaluateExpression(`len([${"1, ".repeat(MAX_LIST_ITEMS - 1)}1])`, {})).toEqual({
      neg: false,
      int: String(MAX_LIST_ITEMS),
      frac: "",
    });
  });
});

describe("safety", () => {
  it("exposes typed errors that extend Error", () => {
    expect(new ExpressionSyntaxError("x", { position: 0 })).toBeInstanceOf(ExpressionError);
    expect(new ExpressionEvalError("x", { position: null })).toBeInstanceOf(ExpressionError);
    expect(new ExpressionEvalError("x", { position: null })).toBeInstanceOf(Error);
  });

  it("never evaluates dunder attributes", () => {
    expect(() => evaluateExpression("().__class__ == 1", {})).toThrow(ExpressionSyntaxError);
  });

  it("rejects underscore roots at parse time", () => {
    expect(() => evaluateExpression("__import__('os') == 1", {})).toThrow(ExpressionSyntaxError);
  });

  it("reports unknown roots as eval errors, not KeyErrors", () => {
    try {
      evaluateExpression("session.user == 1", {});
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ExpressionEvalError);
      expect(error).not.toBeInstanceOf(ExpressionSyntaxError);
      expect(String((error as Error).message)).toContain("unknown name");
    }
  });
});

describe("contexts", () => {
  it("converts float context values exactly", () => {
    expect(evaluateExpression("doc.x == 0.1", { doc: { x: 0.1 } })).toBe(true);
  });

  it("converts integer context values to decimals", () => {
    expect(evaluateExpression("doc.qty == 3", { doc: { qty: 3 } })).toBe(true);
  });

  it("accepts a Date object for today", () => {
    const today = new Date(Date.UTC(2026, 9, 30));
    expect(evaluateExpression("today == date('2026-10-30')", { today })).toBe(true);
  });

  it("rejects garbage for today", () => {
    expect(() => evaluateExpression("today() == today", { today: "tomorrow" })).toThrow(
      ExpressionEvalError,
    );
  });

  it("rejects a non-record doc", () => {
    expect(() => evaluateExpression("doc == null", { doc: [1] })).toThrow(ExpressionEvalError);
  });

  it("falls back to the system date without today", () => {
    const value = evaluateExpression("today()", {});
    expect(value).toMatchObject({ kind: "date" });
  });

  it("ignores prototype properties on plain-object contexts", () => {
    const doc = JSON.parse('{"constructor": 1}') as Record<string, unknown>;
    expect(evaluateExpression("doc.constructor == 1", { doc })).toBe(true);
    expect(evaluateExpression("doc.toString == null", { doc })).toBe(true);
  });
});

describe("toTagged", () => {
  it("rejects records", () => {
    expect(() => toTagged(new Map([["a", null]]))).toThrow();
  });
});

describe.each([
  [null, false],
  [true, true],
  [false, false],
  [{ neg: false, int: "0", frac: "" }, false],
  [{ neg: false, int: "0", frac: "00" }, false],
  [{ neg: false, int: "0", frac: "01" }, true],
  ["", false],
  ["x", true],
  [[], false],
  [[null], true],
])("isTruthy(%j)", (given, expected) => {
  it(`is ${expected}`, () => {
    expect(isTruthy(given as ExprValue)).toBe(expected);
  });
});

describe("dates are truthy", () => {
  it("treats a date value as true", () => {
    expect(isTruthy({ kind: "date", iso: "2026-01-01" })).toBe(true);
  });
});
