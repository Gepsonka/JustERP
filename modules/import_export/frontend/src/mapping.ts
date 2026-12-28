/**
 * Client-side import column-mapping helpers (issue #52). The server
 * suggests a mapping (label match, then field-name match); this module
 * merges user overrides on top and flags what still needs attention.
 * Pure functions, covered by `mapping.test.ts`.
 */
import type { I18nContextValue } from "@justerp/engine";
import type { FileReading, ImportPreviewField, MappedPreview } from "./transferApi.js";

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

/** Outcome of the dry run for the wizard, e.g. "10 rows checked, no problems found." */
export function validationSummary(preview: MappedPreview, t: I18nContextValue["t"]): string {
  const { valid, invalid } = preview.validation;
  const total = valid + invalid;
  if (total === 0) return t("import_export.import.sample.none");
  if (invalid === 0) return t("import_export.import.sample.valid", { total });
  return t("import_export.import.sample.invalid", { invalid, total });
}

/** Whether the file can be imported as it is read: every way is known, and nothing speaks against it. */
export function isUnderstood({ decimal_sign, date_order, contradictions }: FileReading): boolean {
  const known = [decimal_sign, date_order].every(
    (way) => (way.value !== null || !way.matters) && way.problem === null,
  );
  return known && contradictions.length === 0;
}
