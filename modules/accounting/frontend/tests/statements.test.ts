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
    expect(formatStatementMoney("301.50", "HUF", "hu")).toBe("301,50\u00a0Ft");
    expect(formatStatementMoney("302", "HUF", "hu")).toBe("302\u00a0Ft");
    expect(formatStatementMoney("0.40", "HUF", "hu")).toBe("0,40\u00a0Ft");
    expect(formatStatementMoney("1234.5", "EUR", "hu")).toBe("1\u00a0234,50\u00a0EUR");
    expect(formatStatementMoney("1234.5", "JPY", "ja")).toBe("￥1,235");
    expect(formatStatementMoney("1234.5", null, "de")).toBe("1.234,50");
  });
});
import { statementColumnLabel } from "../src/statements.js";

describe("statement column labels", () => {
  const t = (key: string, args?: Record<string, unknown>): string => {
    if (key === "accounting.statements.as_of") return "Állapot ekkor";
    if (key === "accounting.statements.period_range") return `${args?.["from"]} – ${args?.["to"]}`;
    return key;
  };
  const column = {
    label: "As of 2026-12-31",
    label_code: "as_of" as const,
    label_args: { date: "2026-12-31" },
    start_date: null,
    end_date: "2026-12-31",
  };
  it("translates the backend as-of code instead of showing English data", () => {
    expect(statementColumnLabel(column, "hu", t)).toBe("Állapot ekkor 2026. dec. 31.");
    expect(statementColumnLabel(column, "en", t)).toBe("Állapot ekkor Dec 31, 2026");
  });
  it("prefers the backend label_args over the raw period dates", () => {
    expect(statementColumnLabel({ ...column, label_args: { date: "2026-11-30" } }, "hu", t)).toBe(
      "Állapot ekkor 2026. nov. 30.",
    );
  });
  it("formats ranges and single dates in the locale", () => {
    expect(
      statementColumnLabel(
        {
          label: "2026-01-01 - 2026-01-31",
          label_code: "range",
          start_date: "2026-01-01",
          end_date: "2026-01-31",
        },
        "hu",
        t,
      ),
    ).toBe("2026. jan. 1. – 2026. jan. 31.");
    expect(
      statementColumnLabel(
        {
          label: "2026-01-01",
          label_code: "date",
          start_date: "2026-01-01",
          end_date: "2026-01-01",
        },
        "hu",
        t,
      ),
    ).toBe("2026. jan. 1.");
  });
});
