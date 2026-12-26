import type { FieldDef } from "./types.js";

/**
 * What a stored select value is called in the user's language. Filters, moves
 * and saves always use the value itself; only the text on screen is translated.
 * Values without a label (stale data, workflow states) read as they are stored.
 */
export function choiceLabel(field: FieldDef | undefined, value: string): string {
  const choice = field?.options?.choices?.find(
    (item) => typeof item !== "string" && item.value === value,
  );
  return typeof choice === "object" ? (choice.label ?? value) : value;
}
