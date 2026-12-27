import {
  choiceLabel,
  fieldLabel,
  stateStyleTone,
  type Document,
  type EntityMeta,
  type FieldDef,
  type LayoutNode,
  type WorkflowDefinition,
} from "@justerp/engine";
import { formatFieldValue, type StatusTone } from "@justerp/ui";

export interface ColumnSpec {
  field: string;
  label: string;
  sortable: boolean;
  type: FieldDef["type"];
  /** Field definition, absent for engine-managed columns (`workflow_state`). */
  def?: FieldDef;
}

function findTable(nodes: LayoutNode[]): LayoutNode[] | null {
  for (const node of nodes) {
    if ("table" in node) return node.children ?? [];
    if ("tab" in node || "section" in node) {
      const found = findTable(node.children ?? []);
      if (found !== null) return found;
    }
  }
  return null;
}

function fieldByName(meta: EntityMeta, name: string): FieldDef | undefined {
  return meta.fields.find((field) => field.name === name);
}

/** Columns from the list layout, falling back to `in_list_view` fields. */
export function columnSpecs(meta: EntityMeta, layout: LayoutNode[] | null): ColumnSpec[] {
  if (layout !== null) {
    const tableChildren = findTable(layout);
    if (tableChildren !== null) {
      const specs: ColumnSpec[] = [];
      for (const child of tableChildren) {
        if ("column" in child) {
          // A tenant `view_patch` may hide list columns, like form fields (#41).
          if (child.column.hidden === true) continue;
          const def = fieldByName(meta, child.column.field);
          if (def === undefined) continue;
          specs.push({
            field: def.name,
            label: child.column.label ?? fieldLabel(def),
            sortable: def.storage !== "custom",
            type: def.type,
            def,
          });
        }
      }
      if (specs.length > 0) return specs;
    }
  }
  return meta.fields
    .filter((field) => field.in_list_view === true)
    .map((field) => ({
      field: field.name,
      label: fieldLabel(field),
      sortable: field.storage !== "custom",
      type: field.type,
      def: field,
    }));
}

/** Generic cell text: no per-field special cases. */
export function formatCellValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map((item) => formatCellValue(item)).join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  return String(value);
}

/** Cell text of a field: choices by their label, moments in local time, the rest as it is. */
export function displayValue(field: FieldDef | undefined, value: unknown, locale?: string): string {
  if (typeof value === "string") {
    return field?.type === "datetime"
      ? formatFieldValue(field, value, { locale, yes: "", no: "" })
      : choiceLabel(field, value);
  }
  if (Array.isArray(value)) {
    return value.map((item) => displayValue(field, item, locale)).join(", ");
  }
  return formatCellValue(value);
}

/**
 * Presentational status tone for select cells. Keyword-based on purpose:
 * there is no tone metadata, so unrecognized values stay neutral.
 */
export function toneForStatus(value: string): StatusTone {
  const normalized = value.toLowerCase();
  if (/active|paid|approved|success|complet|shipped/.test(normalized)) return "success";
  if (/pending|lead|new|trial|draft|progress/.test(normalized)) return "info";
  if (/fail|error|overdue|cancel|block|bann/.test(normalized)) return "danger";
  return "neutral";
}

/** Badge tone of a select value: the workflow's style for its state, else by keyword. */
export function badgeTone(
  spec: ColumnSpec,
  value: string,
  workflow: WorkflowDefinition | null,
): StatusTone {
  if (spec.field !== "workflow_state" || workflow === null) return toneForStatus(value);
  return stateStyleTone(workflow.states.find((state) => state.name === value)?.style);
}

/** A record of the current page with its stable id. */
export interface ListRecord {
  id: string;
  record: Document;
}

/**
 * Display identifier for a row: the document's naming-series `name`
 * (e.g. `CUST-00001`), falling back to the UUID only when `name` is
 * absent (older fixtures, partial field selections).
 */
export function recordName(row: Document, fallbackId: string): string {
  const name: unknown = row.name;
  return typeof name === "string" && name !== "" ? name : fallbackId;
}

export function initialsOf(name: string): string {
  const words = name.split(/\s+/).filter((word) => word !== "");
  if (words.length === 0) return "–";
  const first = words[0]?.[0] ?? "";
  const second = words.length > 1 ? (words[1]?.[0] ?? "") : (words[0]?.slice(1, 2) ?? "");
  return `${first}${second}`.toUpperCase();
}
