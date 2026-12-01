import { describe, expect, it } from "vitest";
import vectorsJson from "../../../schemas/expressions/vectors.json";
import { decimalToString, parseDecimal } from "../src/expressions/decimal.js";
import {
  evaluateExpression,
  ExpressionEvalError,
  ExpressionSyntaxError,
  toTagged,
  type TaggedValue,
} from "../src/expressions/index.js";

interface ResultVector {
  id: string;
  expression: string;
  context: Record<string, unknown>;
  result: TaggedValue;
}

interface ErrorVector {
  id: string;
  expression: string;
  context: Record<string, unknown>;
  error: "syntax" | "eval";
}

type Vector = ResultVector | ErrorVector;

const vectors = (vectorsJson as { vectors: Vector[] }).vectors;

/** Canonicalize a tagged value so decimals compare by value, not spelling. */
function canonical(tagged: TaggedValue): unknown {
  switch (tagged.type) {
    case "null":
      return { type: "null" };
    case "boolean":
      return { type: "boolean", value: tagged.value };
    case "decimal":
      return { type: "decimal", value: decimalToString(parseDecimal(tagged.value)) };
    case "string":
      return { type: "string", value: tagged.value };
    case "date":
      return { type: "date", value: tagged.value };
    case "list":
      return { type: "list", value: tagged.value.map(canonical) };
  }
}

describe("shared conformance vectors", () => {
  for (const vector of vectors) {
    it(vector.id, () => {
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
      const context = (vector.context ?? {}) as Parameters<typeof evaluateExpression>[1];
      if ("result" in vector) {
        if ("error" in vector)
          throw new Error(`${vector.id}: vector needs exactly one of result/error`);
        const actual = toTagged(evaluateExpression(vector.expression, context));
        expect(canonical(actual)).toEqual(canonical(vector.result));
        return;
      }
      const expected = vector.error === "syntax" ? ExpressionSyntaxError : ExpressionEvalError;
      try {
        evaluateExpression(vector.expression, context);
      } catch (error) {
        expect(error).toBeInstanceOf(expected);
        expect((error as ExpressionSyntaxError).position).not.toBeNull();
        return;
      }
      expect.unreachable(`${vector.id}: expected ${vector.error} error`);
    });
  }
});
