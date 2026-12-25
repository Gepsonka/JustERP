import type { FieldDef } from "@justerp/engine";

const TEXT_TYPES = new Set(["data", "text", "select", "dynamic_link"]);
const MAX_DETAILS = 4;

export interface CardColumns {
  title: FieldDef | undefined;
  /** The other columns, most important first. */
  details: FieldDef[];
}

/**
 * Which child column names a row and which ones describe it. Compiled
 * metadata lists the columns alphabetically, so importance comes from the
 * column itself: a link (the item, the account) names the row, required
 * columns and amounts come before the rest.
 */
export function cardColumns(columns: FieldDef[]): CardColumns {
  const candidates = [
    (column: FieldDef) => column.type === "link" && column.required === true,
    (column: FieldDef) => column.type === "link",
    (column: FieldDef) => TEXT_TYPES.has(column.type) && column.required === true,
    (column: FieldDef) => TEXT_TYPES.has(column.type),
    () => true,
  ];
  let title: FieldDef | undefined;
  for (const candidate of candidates) {
    title ??= columns.find(candidate);
  }
  const rank = (column: FieldDef): number =>
    column.required === true ? 0 : column.type === "currency" ? 1 : 2;
  const details = columns
    .filter((column) => column !== title)
    .sort((left, right) => rank(left) - rank(right));
  return { title, details };
}

/** Details worth a line on the card: filled in, and not an optional zero. */
export function visibleDetails(details: FieldDef[], row: Record<string, unknown>): FieldDef[] {
  return details
    .filter((column) => {
      const value = row[column.name];
      if (value === null || value === undefined || value === "" || value === false) return false;
      return column.required === true || Number(value) !== 0;
    })
    .slice(0, MAX_DETAILS);
}

/** A row nobody typed anything into yet. */
export function isEmptyRow(row: Record<string, unknown> | undefined): boolean {
  return Object.values(row ?? {}).every(
    (value) => value === null || value === undefined || value === "" || value === false,
  );
}

/** Copy of a list with one element moved. */
export function moveItem<TItem>(items: readonly TItem[], from: number, to: number): TItem[] {
  const next = [...items];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}
