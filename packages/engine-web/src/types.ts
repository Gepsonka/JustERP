/** Select choices: plain values or `{ value, label }` pairs. */
export type FieldChoice = string | { value: string; label?: string };

/**
 * Display and behavior options carried by compiled metadata (`meta.field.options`).
 * Widgets read only the keys they understand and ignore the rest, so older
 * metadata keeps working when new keys are added.
 */
export interface FieldOptions {
  /** Select / multi-select choices. */
  choices?: FieldChoice[];
  /** Link target entity, e.g. `crm.Customer`. */
  target?: string;
  /** Dynamic-link candidate entities. */
  targets?: string[];
  /** Decimal places for numeric widgets. */
  precision?: number;
  /** ISO currency code for currency widgets (e.g. `USD`). */
  currency?: string;
  /** Document field holding the ISO currency code. */
  currency_field?: string;
  /** Check widget presentation: `"checkbox"` (default) or `"switch"`. */
  variant?: string;
  /** Child-table columns for `table` fields. */
  fields?: FieldDef[];
  /** Accepted file types for `attachment` / `image` fields. */
  accept?: string;
  /** Input placeholder. */
  placeholder?: string;
  /** Help text shown below the control. */
  help?: string;
  [key: string]: unknown;
}

export interface FieldDef {
  name: string;
  type: string;
  required?: boolean;
  read_only?: boolean;
  label?: string;
  /** Show/hide expression evaluated against `{ doc, user, today }`. */
  depends_on?: string | null;
  options?: FieldOptions;
}

export interface EntityMeta {
  entity: string;
  label: string;
  fields: FieldDef[];
}
