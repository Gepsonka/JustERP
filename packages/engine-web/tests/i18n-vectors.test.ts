/**
 * Shared message-format conformance vectors, TypeScript side (issue #254).
 *
 * Runs the SAME `erp_core/i18n/vectors.json` file as the Python test
 * (`packages/erp-core/tests/test_i18n_vectors.py`) through the
 * reference implementation (`intl-messageformat`): a drift between the
 * Python twin and the reference fails a test on one side or the other.
 * Date/time vectors pin UTC (see `format.ts`); both runners normalize
 * Unicode spaces before comparing.
 */
import { describe, expect, it } from "vitest";
import vectorsJson from "../../erp-core/src/erp_core/i18n/vectors.json";
import { formatMessage } from "../src/i18n/format.js";

interface CaseVector {
  id: string;
  locale: string;
  pattern: string;
  args: Record<string, unknown>;
  expected: string;
}

interface ErrorVector {
  id: string;
  locale?: string;
  pattern: string;
  args?: Record<string, unknown>;
  reason: string;
}

const SPACE_RE = /[\u00a0\u202f\u2009]+/g;

function normalize(text: string): string {
  return text.replace(SPACE_RE, " ").trim();
}

const cases = (vectorsJson as { cases: CaseVector[] }).cases;
const errors = (vectorsJson as { errors: ErrorVector[] }).errors;

describe("shared message-format vectors", () => {
  for (const vector of cases) {
    it(`formats like Python: ${vector.id}`, () => {
      // Number inputs may arrive as strings over JSON (Babel coerces them
      // too); every other arg passes through untouched.
      const args = { ...vector.args };
      expect(normalize(formatMessage(vector.pattern, vector.locale, args))).toBe(
        normalize(vector.expected),
      );
    });
  }

  for (const vector of errors) {
    it(`throws like Python: ${vector.id}`, () => {
      expect(() =>
        formatMessage(vector.pattern, vector.locale ?? "en", vector.args ?? {}),
      ).toThrow();
    });
  }
});
