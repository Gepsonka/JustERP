import type { FieldDef } from "@justerp/engine";
import { afterEach, expect, it, vi } from "vitest";
import { displayValue } from "./listColumns.js";

afterEach(() => vi.unstubAllEnvs());

it("a list shows a moment in local time, like the form", () => {
  vi.stubEnv("TZ", "Europe/Budapest");
  const def: FieldDef = { name: "at", type: "datetime", label: "At" };
  expect(displayValue(def, "2026-07-15T10:00:00+00:00", "en")).toBe("07/15/2026, 12:00 PM");
  expect(displayValue({ ...def, type: "data" }, "2026-07-15T10:00")).toBe("2026-07-15T10:00");
});
