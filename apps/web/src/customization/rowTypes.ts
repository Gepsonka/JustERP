import type { FieldDef } from "@justerp/engine";

export interface RowTypes {
  /** Row types a person can fill, each with the labels of the tables that use it. */
  writable: { entity: string; label: string }[];
  /** Labels of the tables whose rows only the system writes. */
  locked: string[];
}

/** The row types of a document's tables, for the Customize dialog (#554). */
export function rowTypes(fields: readonly FieldDef[]): RowTypes {
  const tables = fields.filter((field) => field.type === "table");
  const writable = new Map<string, string[]>();
  for (const table of tables) {
    if (table.read_only === true || table.target === undefined || table.target === null) continue;
    writable.set(table.target, [...(writable.get(table.target) ?? []), table.label ?? table.name]);
  }
  return {
    writable: [...writable].map(([entity, labels]) => ({ entity, label: labels.join(", ") })),
    locked: tables
      .filter((table) => table.read_only === true && !writable.has(String(table.target)))
      .map((table) => table.label ?? table.name),
  };
}
