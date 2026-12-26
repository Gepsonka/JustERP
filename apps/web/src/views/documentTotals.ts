import type { EntityMeta, FieldDef, LayoutNode } from "@justerp/engine";

/** Field names a form layout shows, in order; parts a tenant hid are skipped. */
export function shownFields(nodes: LayoutNode[]): string[] {
  return nodes.flatMap((node) => {
    if ("field" in node) return node.field.hidden === true ? [] : [node.field.field];
    if ("tab" in node) return node.tab.hidden === true ? [] : shownFields(node.children ?? []);
    if ("section" in node) {
      return node.section.hidden === true ? [] : shownFields(node.children ?? []);
    }
    return [];
  });
}

/**
 * The amounts of a document with child rows (subtotal, tax, grand total):
 * its currency fields, in the order the form shows them. Documents without
 * a child table have none, because nothing adds up there.
 */
export function documentTotals(meta: EntityMeta, layout: LayoutNode[]): FieldDef[] {
  if (!meta.fields.some((field) => field.type === "table")) return [];
  return shownFields(layout).flatMap((name) => {
    const def = meta.fields.find((field) => field.name === name);
    return def?.type === "currency" ? [def] : [];
  });
}

/** The one amount worth keeping in view while the form scrolls. */
export function headlineTotal(totals: FieldDef[]): FieldDef | undefined {
  return totals.find((field) => field.name === "grand_total") ?? totals.at(-1);
}
