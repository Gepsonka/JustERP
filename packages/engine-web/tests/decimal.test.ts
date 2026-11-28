import { describe, expect, it } from "vitest";
import {
  currencyFractionDigits,
  decimalStringFromValue,
  formatCurrencyDecimal,
  formatDecimalString,
  formatPercentScaled,
  formatPercentValue,
  getDecimalSeparators,
  parseDecimalInput,
  roundDecimalString,
  scalePercentString,
} from "../src/decimal.js";

describe("decimalStringFromValue", () => {
  it("preserves API strings exactly, including trailing zeros", () => {
    expect(decimalStringFromValue("39.98")).toBe("39.98");
    expect(decimalStringFromValue("19.00")).toBe("19.00");
    expect(decimalStringFromValue("12345678901234567890.12")).toBe("12345678901234567890.12");
  });

  it("converts finite numbers exactly for older fixtures", () => {
    expect(decimalStringFromValue(1.5)).toBe("1.5");
    expect(decimalStringFromValue(0)).toBe("0");
  });

  it("maps empty and invalid inputs to null", () => {
    expect(decimalStringFromValue(null)).toBeNull();
    expect(decimalStringFromValue(undefined)).toBeNull();
    expect(decimalStringFromValue("")).toBeNull();
    expect(decimalStringFromValue("   ")).toBeNull();
    expect(decimalStringFromValue("abc")).toBeNull();
    expect(decimalStringFromValue(Number.NaN)).toBeNull();
  });
});

describe("parseDecimalInput", () => {
  it("strips en grouping back to an exact string", () => {
    expect(parseDecimalInput("1,234.50", "en-US")).toBe("1234.50");
    expect(parseDecimalInput("99.25", "en-US")).toBe("99.25");
  });

  it("maps the de decimal separator and grouping", () => {
    expect(parseDecimalInput("1.234,50", "de-DE")).toBe("1234.50");
    expect(parseDecimalInput("1 234,50", "hu")).toBe("1234.50");
    expect(parseDecimalInput("1\u00a0234,50", "hu")).toBe("1234.50");
    // Dot grouping with a comma decimal is ambiguous in hu: refuse it.
    expect(parseDecimalInput("1.234,56", "hu")).toBeNull();
  });

  it("clears on empty and rejects malformed input", () => {
    expect(parseDecimalInput("", "en-US")).toBeNull();
    expect(parseDecimalInput("   ", "en-US")).toBeNull();
    expect(parseDecimalInput("abc", "en-US")).toBeNull();
    expect(parseDecimalInput("12.34.56", "en-US")).toBeNull();
  });
});

describe("roundDecimalString", () => {
  it("pads and rounds half up without float64", () => {
    expect(roundDecimalString("1234.5", 2)).toBe("1234.50");
    expect(roundDecimalString("1.235", 2)).toBe("1.24");
    expect(roundDecimalString("1.234", 2)).toBe("1.23");
    expect(roundDecimalString("9.995", 2)).toBe("10.00");
    expect(roundDecimalString("1.5", 0)).toBe("2");
    expect(roundDecimalString("1.4", 0)).toBe("1");
  });
});

describe("formatDecimalString", () => {
  it("groups per locale while keeping the fraction exact", () => {
    expect(formatDecimalString("1234.5", "en-US")).toBe("1,234.5");
    expect(formatDecimalString("1234.5", "de-DE")).toBe("1.234,5");
    expect(formatDecimalString("12345678901234567890.12", "en-US")).toBe(
      "12,345,678,901,234,567,890.12",
    );
  });

  it("rounds only when a precision cap is set", () => {
    expect(
      formatDecimalString("1234.5", "en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }),
    ).toBe("1,234.50");
  });

  it("reads separators per locale", () => {
    expect(getDecimalSeparators("en-US")).toEqual({ group: ",", decimal: "." });
    expect(getDecimalSeparators("de-DE")).toEqual({ group: ".", decimal: "," });
  });
});

describe("formatCurrencyDecimal", () => {
  it("wraps the exact number with the locale currency", () => {
    expect(formatCurrencyDecimal("1234", "USD", "en-US")).toBe("$1,234.00");
    expect(formatCurrencyDecimal("12345678901234567890.12", "USD", "en-US")).toBe(
      "$12,345,678,901,234,567,890.12",
    );
  });

  it("uses CLDR's own currency scale when asked (HUF is 0)", () => {
    expect(currencyFractionDigits("HUF", "hu")).toBe(0);
    expect(currencyFractionDigits("JPY", "ja")).toBe(0);
    expect(currencyFractionDigits("KWD", "en")).toBe(3);
    expect(currencyFractionDigits("EUR", "de")).toBe(2);
    expect(formatCurrencyDecimal("1234.56", "HUF", "hu", 0)).toBe("1\u00a0235\u00a0Ft");
    expect(formatCurrencyDecimal("1234.50", "EUR", "hu", 2)).toBe("1\u00a0234,50\u00a0EUR");
  });

  it("never hides stored fillér and aligns HUF across locales", () => {
    expect(formatCurrencyDecimal("301.50", "HUF", "hu")).toBe("301,50\u00a0Ft");
    expect(formatCurrencyDecimal("100.50", "HUF", "hu")).toBe("100,50\u00a0Ft");
    expect(formatCurrencyDecimal("0.40", "HUF", "hu")).toBe("0,40\u00a0Ft");
    expect(formatCurrencyDecimal("302", "HUF", "hu")).toBe("302\u00a0Ft");
    expect(formatCurrencyDecimal("302.00", "HUF", "hu")).toBe("302\u00a0Ft");
    expect(formatCurrencyDecimal("-301.50", "huf", "hu")).toBe("-301,50\u00a0Ft");
    expect(formatCurrencyDecimal("301.50", "HUF", "en")).toBe("HUF\u00a0301.50");
    expect(formatCurrencyDecimal("301.50", "HUF", "ja")).toBe("HUF\u00a0301.50");
    expect(formatCurrencyDecimal("302", "JPY", "ja")).toBe("￥302");
    expect(formatCurrencyDecimal("301.5", "JPY", "ja")).toBe("￥302");
    expect(formatCurrencyDecimal("301.5", "KWD", "en")).toBe("KWD\u00a0301.500");
    expect(formatCurrencyDecimal("302", "EUR", "hu")).toBe("302,00\u00a0EUR");
    expect(formatCurrencyDecimal("-302", "EUR", "hu")).toBe("-302,00\u00a0EUR");
  });
});

describe("percent helpers", () => {
  it("scales by 100 exactly", () => {
    expect(scalePercentString("0.25")).toBe("25");
    expect(scalePercentString("7.5")).toBe("750");
  });

  it("formats engine percents per locale", () => {
    expect(formatPercentScaled("0.25", "en")).toContain("25");
    expect(formatPercentScaled("0.25", "en")).toContain("%");
  });

  it("formats API 0-100 percents without scaling", () => {
    expect(formatPercentValue("19", "en")).toBe("19%");
    expect(formatPercentValue("19", "de")).toBe("19\u00a0%");
    expect(formatPercentValue("19.5", "hu")).toBe("19,5%");
    expect(formatPercentValue("-2.5", "en")).toBe("-2.5%");
  });
});
