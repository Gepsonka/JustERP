import { type FieldDef, type LayoutNode, initialValue, isEditable } from "@justerp/engine";

const TEXT_TYPES = new Set(["data", "text", "select", "dynamic_link"]);
const MAX_DETAILS = 4;

export interface CardColumns {
  title: FieldDef | undefined;
  /** The other columns, most important first. */
  details: FieldDef[];
}

/**
 * Which child column names a row on a card and which ones describe it. A card
 * has room for a few, so importance comes from the column itself: a link (the
 * item, the account) names the row, required columns and amounts come before
 * the rest.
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

/** What a new row starts with: the defaults the server would fill in. */
export function newRow(columns: FieldDef[]): Record<string, unknown> {
  const filled = columns.map((column) => [column.name, initialValue(column)] as const);
  return Object.fromEntries(filled.filter(([, value]) => value !== null));
}

/** Whether nobody typed anything into the row yet: it is as it `started`. */
export function isUntouched(
  row: Record<string, unknown> | undefined,
  started: Record<string, unknown>,
): boolean {
  const names = new Set([...Object.keys(row ?? {}), ...Object.keys(started)]);
  return [...names].every((name) => isSameCell(row?.[name], started[name]));
}

/** Compares by meaning: no value, an empty text and "off" are the same, and so are 1 and "1.0". */
function isSameCell(left: unknown, right: unknown): boolean {
  const [one, other] = [left, right].map((value) =>
    value === undefined || value === "" || value === false ? null : value,
  );
  if (one === null || other === null) return one === other;
  if (typeof one === "number" || typeof other === "number") return Number(one) === Number(other);
  return JSON.stringify(one) === JSON.stringify(other);
}

/** Copy of a list with one element more. */
export function insertItem<TItem>(items: readonly TItem[], at: number, item: TItem): TItem[] {
  return [...items.slice(0, at), item, ...items.slice(at)];
}

/** Copy of a list with one element moved. */
export function moveItem<TItem>(items: readonly TItem[], from: number, to: number): TItem[] {
  const next = [...items];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

/** A column the grid shows. */
export interface GridColumn {
  def: FieldDef;
  /** Width in pixels at the browser's normal text size; without one the type decides. */
  width?: number;
}

function positiveWidth(raw: unknown): number | undefined {
  return typeof raw === "number" && Number.isFinite(raw) && raw > 0 ? raw : undefined;
}

/**
 * Which columns the grid shows, in which order. The form view decides with
 * `column` nodes below its table field, else the child entity with
 * `options.in_grid` on its fields; without either all columns show. The row's
 * sheet always has every column.
 */
export function gridColumns(columns: FieldDef[], view: readonly LayoutNode[] = []): GridColumn[] {
  const chosen = view.flatMap((node) => {
    if (!("column" in node) || node.column.hidden === true) return [];
    const def = columns.find((column) => column.name === node.column.field);
    if (def === undefined) return [];
    const { label, width } = node.column;
    return [toGridColumn(label === undefined ? def : { ...def, label }, positiveWidth(width))];
  });
  if (chosen.length > 0) return chosen;
  const marked = columns.filter((column) => column.options?.in_grid === true);
  return (marked.length > 0 ? marked : columns).map((column) => toGridColumn(column));
}

function toGridColumn(def: FieldDef, viewWidth?: number): GridColumn {
  const width = viewWidth ?? positiveWidth(def.options?.width);
  return width === undefined ? { def } : { def, width };
}

/** What a person entered into a row: no id, no place, nothing the server computes. */
export function copyRow(
  columns: FieldDef[],
  row: Record<string, unknown>,
): Record<string, unknown> {
  const entered = columns.filter((column) => isEditable(column) && row[column.name] !== undefined);
  return Object.fromEntries(entered.map((column) => [column.name, row[column.name]]));
}
