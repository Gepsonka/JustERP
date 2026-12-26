import type { Document, EntityMeta, FieldDef, KanbanConfig, LayoutNode } from "@justerp/engine";

/** Fallback page size when the layout sets no `card_limit`. */
export const DEFAULT_CARD_LIMIT = 20;

/** Sender value for cards whose group field is empty. */
export const UNASSIGNED_COLUMN = "Unassigned";

function findKanban(nodes: LayoutNode[]): KanbanConfig | null {
  for (const node of nodes) {
    if ("kanban" in node) return node.kanban;
    if ("tab" in node || "section" in node) {
      const found = findKanban(node.children ?? []);
      if (found !== null) return found;
    }
  }
  return null;
}

/** Board config from the compiled kanban layout, or `null` when absent. */
export function parseKanbanConfig(layout: LayoutNode[] | null): KanbanConfig | null {
  if (layout === null) return null;
  return findKanban(layout);
}

/** Select choices in declared order; bare strings become `{value,label}` pairs. */
export function groupChoices(field: FieldDef | undefined): string[] {
  const choices = field?.options?.choices ?? [];
  return choices.map((choice) =>
    // eslint-disable-next-line @typescript-eslint/no-base-to-string, @typescript-eslint/no-unnecessary-condition -- the value is a JSON scalar at runtime; String() is the intended conversion; runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    typeof choice === "string" ? choice : (choice.value ?? String(choice)),
  );
}

/** Column key for one record: the raw group value, or Unassigned when empty. */
export function columnKeyOf(record: Document, groupBy: string): string {
  const value = record[groupBy];
  if (typeof value === "string" && value !== "") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return UNASSIGNED_COLUMN;
}

/** Group records by the `group_by` field, preserving first-seen order. */
export function groupRecords(records: Document[], groupBy: string): Map<string, Document[]> {
  const groups = new Map<string, Document[]>();
  for (const record of records) {
    const key = columnKeyOf(record, groupBy);
    const bucket = groups.get(key);
    if (bucket === undefined) groups.set(key, [record]);
    else bucket.push(record);
  }
  return groups;
}

export interface OrderedColumn {
  key: string;
  /** True when the value comes from the field choices (not just data). */
  known: boolean;
}

/**
 * Columns in display order: `column_order` first, then declared field
 * choices, then any other values seen in the data, then the Unassigned
 * catch-all. Unknown `column_order` entries are ignored. Empty columns
 * stay visible so cards have a drop target; the column component hides
 * itself once loaded and empty when `show_empty` is false.
 */
export function orderColumns(
  config: KanbanConfig,
  field: FieldDef | undefined,
  seen: Iterable<string>,
): OrderedColumn[] {
  const choices = groupChoices(field);
  const ordered: OrderedColumn[] = [];
  const placed = new Set<string>();
  const place = (key: string, known: boolean): void => {
    if (placed.has(key)) return;
    placed.add(key);
    ordered.push({ key, known });
  };
  for (const key of config.column_order ?? []) {
    if (choices.length > 0 && !choices.includes(key)) continue;
    place(key, choices.includes(key));
  }
  for (const key of choices) place(key, true);
  for (const key of seen) place(key, false);
  place(UNASSIGNED_COLUMN, false);
  return ordered;
}

/**
 * The field a board groups by. A board may group by the approval workflow's
 * state, which the engine manages and metadata does not list: its columns are
 * the workflow's states, and cards move only through the form's steps.
 */
export function groupFieldOf(
  meta: EntityMeta | undefined,
  groupBy: string | undefined,
): FieldDef | undefined {
  if (groupBy === "workflow_state" && meta?.workflow != null) {
    return {
      name: groupBy,
      type: "select",
      read_only: true,
      options: { choices: meta.workflow.states.map((state) => state.name) },
    };
  }
  return meta?.fields.find((field) => field.name === groupBy);
}

/** Card title: explicit title field, entity title field, `name`, then id. */
export function cardTitle(record: Document, meta: EntityMeta, config: KanbanConfig): string {
  const candidates = [config.title_field, meta.title_field, "name"].filter(
    (field): field is string => typeof field === "string" && field !== "",
  );
  for (const field of candidates) {
    const value = record[field];
    if (typeof value === "string" && value !== "") return value;
  }
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  return String(record.id ?? "?");
}

/** PATCH payload for moving a card: the group field plus the record version. */
export function buildMovePayload(
  record: Document,
  groupBy: string,
  target: string,
): { values: Record<string, unknown>; version: number } | null {
  const version = record.version;
  if (typeof version !== "number") return null;
  const values: Record<string, unknown> = { version };
  values[groupBy] = target === UNASSIGNED_COLUMN ? null : target;
  return { values, version };
}
