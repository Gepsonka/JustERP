/**
 * Unit tests for the client-side import mapping helpers (issue #52).
 * The server owns suggestion + coercion; these cover the merge, the
 * attention flags, and the review-step summary the wizard renders.
 */
import { describe, expect, it } from "vitest";
import {
  applyMappingOverrides,
  isFullyMapped,
  missingRequiredFields,
  unmappedColumns,
  validationSummary,
} from "../src/mapping.js";
import type { ImportPreview } from "../src/transferApi.js";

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
  function preview(valid: number, invalid: number): ImportPreview {
    return {
      job: {
        id: "job-1",
        tenant_id: "tenant-1",
        kind: "import",
        entity_key: "test.Customer",
        status: "preview",
        requested_by: "user-1",
        file_name: "w.csv",
        content_type: "text/csv",
        total_rows: valid + invalid,
        done_rows: 0,
        failed_rows: 0,
        expires_at: new Date().toISOString(),
        summary: null,
        has_result: false,
      },
      columns: [],
      suggested_mapping: {},
      fields: [],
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
      'import_export.import.sample.invalid {"invalid":2,"valid":8,"total":10}',
    );
  });

  it("handles an empty sample without dividing by zero", () => {
    expect(validationSummary(preview(0, 0), t)).toBe("import_export.import.sample.none {}");
  });
});
