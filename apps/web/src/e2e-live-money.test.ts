import { describe, expect, it } from "vitest";
import { moneyValue } from "../e2e-live/money";

describe("moneyValue (live pilot specs)", () => {
  const exact = moneyValue("127.50");

  it("accepts the amount with or without a currency symbol on either side", () => {
    for (const shown of ["127.50", "$127.50", "€127.50", "127.50 Ft", "127.50\u00a0€"]) {
      expect(exact.test(shown), shown).toBe(true);
    }
  });

  it("rejects any other number", () => {
    for (const shown of ["1127.50", "127.505", "127.5", "-127.50", "$27.50", "", "$"]) {
      expect(exact.test(shown), shown).toBe(false);
    }
  });

  it("treats regex characters in the amount literally", () => {
    expect(moneyValue("1,000.00").test("$1,000.00")).toBe(true);
    expect(moneyValue("1,000.00").test("$1,000x00")).toBe(false);
  });
});
