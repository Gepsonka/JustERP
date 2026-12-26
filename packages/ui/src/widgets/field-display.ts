import type { FieldDef } from "@justerp/engine";
import { formatDate, formatDateTime } from "./DateWidgets.js";
import { formatNumber, type NumberKind } from "./NumberWidget.js";
import { choiceList } from "./SelectWidget.js";

/** The number format of a field type, or null for other types. */
export function decimalKind(type: string): NumberKind | null {
  if (type === "decimal" || type === "currency" || type === "percent" || type === "quantity") {
    return type;
  }
  return null;
}

export interface FieldDisplayOptions {
  locale?: string;
  /** Currency of the document, for amounts whose field names none. */
  currency?: string;
  /** Text for a checked and an unchecked box. */
  yes: string;
  no: string;
}

/** Read-only text of a field value for cards; empty when there is no value. */
export function formatFieldValue(
  def: FieldDef,
  value: unknown,
  { locale, currency, yes, no }: FieldDisplayOptions,
): string {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "boolean") return value ? yes : no;
  const kind = decimalKind(def.type);
  if (kind !== null && (typeof value === "string" || typeof value === "number")) {
    const shown =
      kind === "currency" && def.options?.currency === undefined && currency !== undefined
        ? { ...def, options: { ...def.options, currency } }
        : def;
    return formatNumber(value, kind, shown, locale);
  }
  if (typeof value === "string") {
    if (def.type === "date") return formatDate(value, locale);
    if (def.type === "datetime") return formatDateTime(value, locale);
    if (def.type === "select") {
      return choiceList(def).find((choice) => choice.value === value)?.label ?? value;
    }
    return value;
  }
  if (typeof value === "number") return new Intl.NumberFormat(locale).format(value);
  if (Array.isArray(value)) {
    return value
      .map((item) => formatFieldValue(def, item, { locale, currency, yes, no }))
      .filter((text) => text !== "")
      .join(", ");
  }
  return JSON.stringify(value);
}
