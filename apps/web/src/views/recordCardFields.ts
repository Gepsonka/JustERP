import type { EntityMeta } from "@justerp/engine";
import type { ColumnSpec } from "./listColumns.js";

const MAX_CARD_DETAILS = 4;

export interface CardFields {
  status: ColumnSpec | undefined;
  details: ColumnSpec[];
}

/**
 * What a list card shows below its title: the state (workflow state, else a
 * field called `status`, else the first select) as a badge, and up to four
 * more list columns in the order the list view declares them.
 */
export function cardFields(meta: EntityMeta, specs: ColumnSpec[]): CardFields {
  const status =
    specs.find((spec) => spec.field === "workflow_state") ??
    specs.find((spec) => spec.field === "status" && spec.type === "select") ??
    specs.find((spec) => spec.type === "select");
  const titleField = meta.title_field ?? "name";
  const details = specs
    .filter((spec) => spec !== status && spec.field !== titleField)
    .slice(0, MAX_CARD_DETAILS);
  return { status, details };
}
