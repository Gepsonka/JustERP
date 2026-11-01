/**
 * Client-side import column-mapping helpers (issue #52). The server
 * suggests a mapping (label match, then field-name match); this module
 * merges user overrides on top and flags what still needs attention.
 * Pure functions, covered by `mapping.test.ts`.
 */
import type { ImportPreview, ImportPreviewField } from "./transferApi.js";

export type ColumnMapping = Record<string, string | null>;

/**
 * Merge the server's suggested mapping with the user's select overrides.
 * Unknown columns keep their suggestion; an explicit `null` unmaps.
 */
export function applyMappingOverrides(
  suggested: Record<string, string | null>,
  overrides: Record<string, string | null>,
): ColumnMapping {
  const merged: ColumnMapping = { ...suggested };
  for (const [column, field] of Object.entries(overrides)) {
    if (column in merged) merged[column] = field;
  }
  return merged;
}

/** Columns the mapping leaves unmapped (skipped on import). */
export function unmappedColumns(mapping: ColumnMapping): string[] {
  return Object.entries(mapping)
    .filter(([, field]) => field === null)
    .map(([column]) => column);
}

/** Required writable fields no column maps to (the run would fail rows). */
export function missingRequiredFields(
  mapping: ColumnMapping,
  fields: ImportPreviewField[],
): ImportPreviewField[] {
  const targets = new Set(Object.values(mapping).filter((field) => field !== null));
  return fields.filter((field) => field.required && !targets.has(field.name));
}

/** True when every preview column maps somewhere (nothing is skipped). */
export function isFullyMapped(mapping: ColumnMapping): boolean {
  return unmappedColumns(mapping).length === 0;
}

/**
 * Human summary of the dry-run validation for the wizard's review step:
 * `"3 of 10 sample rows have problems"`, or `"10 sample rows look valid"`.
 */
export function validationSummary(preview: ImportPreview): string {
  const { valid, invalid } = preview.validation;
  const total = valid + invalid;
  if (total === 0) return "No sample rows to validate";
  if (invalid === 0) {
    return total === 1 ? "1 sample row looks valid" : `${total} sample rows look valid`;
  }
  const bad = invalid === 1 ? "1 sample row has problems" : `${invalid} sample rows have problems`;
  return `${bad} (${valid} of ${total} valid)`;
}
