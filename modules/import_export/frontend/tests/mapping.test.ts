/**
 * Unit tests for the client-side import mapping helpers (issue #52).
 * The server owns suggestion + coercion; these cover the merge, the
 * attention flags, and the review-step summary the wizard renders.
 */
import { describe, expect, it } from "vitest";
import {
  applyMappingOverrides,
  isUnderstood,
  isFullyMapped,
  missingRequiredFields,
  unmappedColumns,
  validationSummary,
} from "../src/mapping.js";
import type { FileReading, MappedPreview } from "../src/transferApi.js";

const SUGGESTED = { "Widget name": "widget_name", Email: null, Phone: "phone" };

describe("applyMappingOverrides", () => {
  it("keeps the suggestion where the user changed nothing", () => {
    expect(applyMappingOverrides(SUGGESTED, {})).toEqual(SUGGESTED);
  });

  it("applies the user's select choice and explicit unmaps", () => {
    expect(applyMappingOverrides(SUGGESTED, { Email: "email", Phone: null })).toEqual({
      "Widget name": "widget_name",
      Email: "email",
      Phone: null,
    });
  });

  it("ignores overrides for unknown columns", () => {
    expect(applyMappingOverrides(SUGGESTED, { Notes: "notes" })).toEqual(SUGGESTED);
  });
});

describe("attention flags", () => {
  it("lists unmapped columns as skipped", () => {
    expect(unmappedColumns({ A: "a", B: null, C: null })).toEqual(["B", "C"]);
  });

  it("reports full mapping only when nothing is skipped", () => {
    expect(isFullyMapped({ A: "a" })).toBe(true);
    expect(isFullyMapped({ A: "a", B: null })).toBe(false);
  });

  it("flags required fields no column maps to", () => {
    const fields = [
      { name: "widget_name", label: "Widget name", type: "data", required: true },
      { name: "email", label: "Email", type: "data", required: false },
    ];
    expect(missingRequiredFields({ Name: "widget_name" }, fields)).toEqual([]);
    expect(missingRequiredFields({ Mail: "email" }, fields)).toEqual([fields[0]]);
  });
});

describe("validationSummary", () => {
  function preview(valid: number, invalid: number): MappedPreview {
    return {
      reading: understood(),
      rows: [],
      validation: { valid, invalid },
    };
  }

  const t = (key: string, args?: Record<string, unknown>) => `${key} ${JSON.stringify(args ?? {})}`;

  it("celebrates an all-valid sample", () => {
    expect(validationSummary(preview(10, 0), t)).toBe(
      'import_export.import.sample.valid {"total":10}',
    );
  });

  it("counts the problem rows for the review step", () => {
    expect(validationSummary(preview(8, 2), t)).toBe(
      'import_export.import.sample.invalid {"invalid":2,"total":10}',
    );
  });

  it("handles an empty sample without dividing by zero", () => {
    expect(validationSummary(preview(0, 0), t)).toBe("import_export.import.sample.none {}");
  });
});

function understood(): FileReading {
  return {
    decimal_sign: { value: ",", source: "file", matters: true, problem: null },
    date_order: { value: null, source: "undecided", matters: false, problem: null },
    contradictions: [],
    hint: null,
    time_zone: null,
    columns: [],
  };
}

describe("isUnderstood", () => {
  it("needs a way for what the file has, and no contradiction", () => {
    const reading = understood();
    expect(isUnderstood(reading)).toBe(true);
    expect(isUnderstood({ ...reading, contradictions: ["two ways"] })).toBe(false);
    const date_order = { ...reading.date_order, matters: true };
    expect(isUnderstood({ ...reading, date_order })).toBe(false);
    const decimal_sign = { ...reading.decimal_sign, problem: "The file is not written so." };
    expect(isUnderstood({ ...reading, decimal_sign })).toBe(false);
  });
});
