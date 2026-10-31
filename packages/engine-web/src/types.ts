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
  /** Link target entity, e.g. `test.Customer`. */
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
  /** Physical storage: `column` (default) or `custom` (tenant JSONB). */
  storage?: string;
  /** Owning module (`tenant` for tenant custom fields). */
  module?: string;
  unique?: boolean;
  default?: unknown;
  /** Link target entity, e.g. `test.Customer` (mirrors `options.target`). */
  target?: string | null;
  permlevel?: number;
  in_list_view?: boolean;
  in_filter?: boolean;
  options?: FieldOptions;
}

/** One node of a compiled form or list layout tree (`ARCHITECTURE.md` §7.4). */
export type LayoutNode =
  | { tab: { id: string; label?: string }; children?: LayoutNode[] }
  | { section: { id: string; label?: string; columns?: number }; children?: LayoutNode[] }
  | { field: { id: string; field: string }; children?: LayoutNode[] }
  | {
      table: { id: string; default_sort_field?: string; default_sort_direction?: string };
      children?: LayoutNode[];
    }
  | { column: { id: string; field: string; label?: string }; children?: LayoutNode[] }
  | { kanban: KanbanConfig; children?: LayoutNode[] }
  | { calendar: CalendarConfig; children?: LayoutNode[] };

/** Board layout: columns come from `group_by` choices at render time. */
export interface KanbanConfig {
  id: string;
  /** Select (or workflow-state) field whose value assigns the column. */
  group_by: string;
  /** Card title field; falls back to the entity `title_field`, then `name`. */
  title_field?: string;
  /** Secondary card lines, in order. */
  card_fields?: string[];
  /** Fields shown as badges on the card. */
  badge_fields?: string[];
  /** Left-to-right column order; unknown values append in first-seen order. */
  column_order?: string[];
  /** Show values with no cards as empty columns (default true). */
  show_empty?: boolean;
  /** Records fetched per column before "Load more" (default 20). */
  card_limit?: number;
}

/** Calendar layout over one date/datetime field. */
export interface CalendarConfig {
  id: string;
  /** Date or datetime field placing the event; no calendar without one. */
  date_field: string;
  /** Optional end field for multi-day spans. */
  end_field?: string;
  /** Event title field; falls back to the entity `title_field`, then `name`. */
  title_field?: string;
  /** Select field tinting the event dot. */
  color_by?: string;
}

/** One compiled view layout, stored or synthesized (§7.4). */
export interface CompiledView {
  key: string;
  view_type: string;
  layout: LayoutNode[];
}

export interface EntityMeta {
  /** Entity key, e.g. `test.Customer`. */
  key: string;
  /** Deprecated alias of `key`; new code uses `key`. */
  entity?: string;
  module: string;
  table: string;
  label: string;
  /** Singleton settings entity (issue #37): one document per tenant. */
  singleton?: boolean;
  naming?: Record<string, unknown> | null;
  title_field?: string | null;
  search_fields?: string[];
  metadata_version: number;
  fields: FieldDef[];
  views: Record<string, CompiledView>;
}

/** A stored document: standard columns plus metadata fields, all flattened. */
export type Document = Record<string, unknown>;

/** One page of a keyset-paginated list (`GET /api/v1/resource/{entity}`). */
export interface ListResponse {
  items: Document[];
  next_cursor: string | null;
}

/** One field problem from a 400 response (`errors: [{ field, message }]`).
 *
 * 409 duplicate responses reuse the same shape with an extra
 * `code: "duplicate"` so the client can tell a unique violation apart
 * from an optimistic-lock conflict.
 */
export interface FieldValidationError {
  field: string;
  message: string;
  code?: string;
}

/** Details carried by a 409 response (`details.current_version`). */
export interface ConflictDetails {
  current_version?: number;
  constraint?: string;
  /** The offending field for a unique violation (absent for lock conflicts). */
  field?: string;
  [key: string]: unknown;
}

/** One tenant custom field from `GET /api/v1/meta/{entity}/custom-fields` (#13). */
export interface CustomField {
  name: string;
  type: string;
  label: string;
  options: string[] | null;
  required: boolean;
  in_list_view: boolean;
  in_filter: boolean;
  help_text: string | null;
}

/** Payload for `POST /api/v1/meta/{entity}/custom-fields` (#13). */
export interface CustomFieldCreate {
  name: string;
  type: string;
  label: string;
  options?: string[] | null;
  required?: boolean;
  in_list_view?: boolean;
  in_filter?: boolean | null;
  help_text?: string | null;
}

/** Payload for `PATCH /api/v1/meta/{entity}/custom-fields/{name}` (#13). */
export interface CustomFieldPatch {
  label?: string;
  options?: string[] | null;
  required?: boolean;
  in_list_view?: boolean;
  in_filter?: boolean | null;
  help_text?: string | null;
}

/** One tenant membership from `GET /api/v1/session/tenants` (§15.1). */
export interface TenantMembership {
  id: string;
  name: string;
  slug: string;
  current: boolean;
}
