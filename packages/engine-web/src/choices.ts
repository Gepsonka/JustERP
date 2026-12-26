import type { FieldDef } from "./types.js";

export interface Choice {
  value: string;
  label: string;
}

/** The choices of a select as `{ value, label }`; the metadata may list bare strings. */
export function choiceList(field: FieldDef | undefined): Choice[] {
  return (field?.options?.choices ?? []).map((choice) =>
    typeof choice === "string"
      ? { value: choice, label: choice }
      : { value: choice.value, label: choice.label ?? choice.value },
  );
}

/**
 * What a stored select value is called in the user's language. Filters, moves
 * and saves always use the value itself; only the text on screen is translated.
 * Values without a label (stale data, workflow states) read as they are stored.
 */
export function choiceLabel(field: FieldDef | undefined, value: string): string {
  return choiceList(field).find((choice) => choice.value === value)?.label ?? value;
}
