import { describe, expect, it } from "vitest";
import { formatStatementMoney, formatStatementPercent } from "../src/statements.js";

describe("statement formatting", () => {
  it("formats percent values per locale without hard-coded spacing", () => {
    expect(formatStatementPercent("12.5", "en")).toBe("12.5%");
    expect(formatStatementPercent("12.5", "hu")).toBe("12,5%");
    expect(formatStatementPercent("12.5", "de")).toBe("12,5\u00a0%");
  });

  it("uses the ledger's two-place scale for statements in every locale", () => {
    expect(formatStatementMoney("1234.5", "EUR", "en")).toBe("€1,234.50");
    expect(formatStatementMoney("1234.5", "EUR", "hu")).toBe("1\u00a0234,50\u00a0EUR");
    expect(formatStatementMoney("1234.5", "JPY", "ja")).toBe("￥1,234.50");
    expect(formatStatementMoney("1234.5", null, "de")).toBe("1.234,50");
  });
});
