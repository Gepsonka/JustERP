import type { Document, EntityMeta, FieldDef } from "./types.js";

/**
 * Label helpers (`ARCHITECTURE.md` §7, §17): compiled metadata carries the
 * display label, but older metadata (or tenant custom fields) may only have
 * the raw field name — fall back to a humanized name (`customer_name` →
 * `Customer name`) so the UI never shows `snake_case`.
 */
export function humanizeFieldName(name: string): string {
  const words = name
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .split(/[\s_\-]+/)
    .filter((word) => word.length > 0)
    .map((word) => word.toLowerCase());
  if (words.length === 0) return name;
  const [first, ...rest] = words as [string, ...string[]];
  const head = first.charAt(0).toUpperCase() + first.slice(1);
  return [head, ...rest].join(" ");
}

/** Compiled label, falling back to the humanized field name. */
export function fieldLabel(field: Pick<FieldDef, "name" | "label">): string {
  if (typeof field.label === "string" && field.label.trim() !== "") {
    return field.label;
  }
  return humanizeFieldName(field.name);
}

/**
 * Record title for the form header: the title field's value, else the
 * naming-series name, else `null` (callers fall back to the entity label).
 */
export function recordTitle(meta: EntityMeta, doc: Document): string | null {
  const titleField = meta.title_field;
  if (typeof titleField === "string" && titleField !== "") {
    const value: unknown = doc[titleField];
    if (typeof value === "string" && value.trim() !== "") {
      return value;
    }
  }
  const name: unknown = doc["name"];
  if (typeof name === "string" && name.trim() !== "") {
    return name;
  }
  return null;
}
