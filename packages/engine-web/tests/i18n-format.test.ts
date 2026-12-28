/**
 * Per-side locale formatting tests (issue #254 §7): the TypeScript
 * `Intl` helpers. Cross-implementation pinning lives in the shared
 * vectors; these cover locales and styles whose CLDR spellings drift
 * between ICU and Babel revisions (documented per case).
 */
import { afterEach, describe, expect, it } from "vitest";
import {
  firstWeekday,
  formatCurrency,
  formatDate,
  formatInteger,
  formatList,
  formatMessage,
  formatNumber,
  formatPercent,
  formatRelativeTime,
} from "../src/i18n/format.js";
import { setTimeZone } from "../src/moments.js";

afterEach(() => setTimeZone(null));

describe("dates in a message", () => {
  it.each(["America/New_York", "Pacific/Pago_Pago", "Pacific/Kiritimati", "Europe/Budapest"])(
    "a day without a time stays that day in %s",
    (zone) => {
      setTimeZone(zone);
      expect(formatMessage("Due {day, date}", "en", { day: "2026-07-01" })).toBe("Due Jul 1, 2026");
    },
  );

  it("a moment is on the day where the reader is", () => {
    const at = { at: "2026-07-01T02:00:00Z" };
    setTimeZone("America/New_York");
    expect(formatMessage("{at, date}", "en", at)).toBe("Jun 30, 2026");
    setTimeZone("Europe/Budapest");
    expect(formatMessage("{at, date}", "en", at)).toBe("Jul 1, 2026");
  });
});

describe("locale formatting", () => {
  it("formats grouped decimals per locale", () => {
    expect(formatNumber(1234.5, "en")).toBe("1,234.5");
    expect(formatNumber(1234.5, "de")).toBe("1.234,5");
    expect(formatInteger(1234.4, "de")).toBe("1.234");
  });

  it("formats decimal strings exactly without float64", () => {
    expect(formatNumber("1234.5", "en")).toBe("1,234.5");
    expect(formatNumber("1234.5", "de")).toBe("1.234,5");
    expect(formatNumber("12345678901234567890.12", "en")).toBe("12,345,678,901,234,567,890.12");
    expect(formatInteger("1234.5", "de")).toBe("1.235");
  });

  it("formats currency per locale", () => {
    expect(formatCurrency(1234.56, "EUR", "de")).toContain("1.234,56");
    expect(formatCurrency(1234.56, "EUR", "de")).toContain("€");
    expect(formatCurrency(1234.56, "USD", "en")).toContain("$1,234.56");
    expect(formatCurrency("1234.56", "USD", "en")).toContain("$1,234.56");
    expect(formatCurrency("12345678901234567890.12", "USD", "en")).toContain(
      "12,345,678,901,234,567,890.12",
    );
  });

  it("formats percent per locale", () => {
    expect(formatPercent(0.25, "en")).toBe("25%");
    expect(formatPercent(0.25, "de")).toContain("25");
    expect(formatPercent("0.25", "en")).toContain("25");
  });

  it("formats stable English dates and German time", () => {
    expect(formatDate("2025-01-12T00:00:00Z", "en")).toBe("Jan 12, 2025");
    // German spellings drift between CLDR revisions; only assert shape.
    expect(formatDate("2025-01-12T00:00:00Z", "de")).toMatch(/12\..*2025/);
    expect(formatDate("2025-01-12T00:00:00Z", "de", "short")).toMatch(/12\.\d\.?\d?\.25/);
  });

  it("joins lists per locale", () => {
    expect(formatList(["a", "b", "c"], "en")).toBe("a, b, and c");
    expect(formatList(["a", "b"], "de")).toContain("und");
  });

  it("phrases relative time in the largest fitting unit", () => {
    const now = new Date("2025-06-01T12:00:00Z");
    expect(formatRelativeTime(new Date("2025-06-01T11:00:00Z"), "en", now)).toBe("1 hour ago");
    expect(formatRelativeTime(new Date("2025-06-01T13:00:00Z"), "en", now)).toContain("in 1 hour");
  });

  it("reads the first weekday from CLDR", () => {
    // Bare tags take the world default (Monday), like Babel on the server.
    expect(firstWeekday("en")).toBe(0);
    expect(firstWeekday("de")).toBe(0);
    expect(firstWeekday("ar")).toBe(0);
    expect(firstWeekday("en-GB")).toBe(0);
    // A region reads its own week where the engine exposes it (Sunday in the US).
    const hasWeekInfo =
      typeof (new Intl.Locale("en-US") as unknown as { getWeekInfo?: unknown }).getWeekInfo ===
      "function";
    expect(firstWeekday("en-US")).toBe(hasWeekInfo ? 6 : 0);
  });
});
