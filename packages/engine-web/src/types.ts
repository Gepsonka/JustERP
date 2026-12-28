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
  /** Field holding the ISO currency code; `parent.<field>` in a row: a field of its document. */
  currency_field?: string;
  /** Every amount is in the company's own currency. */
  company_currency?: boolean;
  /** Currency widgets: a price per unit, shown with every stored decimal place. */
  unit_price?: boolean;
  /** Check widget presentation: `"checkbox"` (default) or `"switch"`. */
  variant?: string;
  /** Child-table columns for `table` fields. */
  fields?: FieldDef[];
  /** Child entities: the parent's grid shows this column (without any marked one, all show). */
  in_grid?: boolean;
  /** Child entities: width of the column in the parent's grid, in pixels. */
  width?: number;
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
  /** Editable on a submitted document (§11); frozen fields stay read-only. */
  allow_on_submit?: boolean;
  /** Effective default comes from the server (country pack or settings). */
  server_default?: boolean;
  /** Not required, but the server refuses to empty it: see `needsValue`. */
  needs_value?: boolean;
  in_list_view?: boolean;
  in_filter?: boolean;
  /** Type `data`: the value is the id of a record. */
  holds_id?: boolean;
  options?: FieldOptions;
}

/** One node of a compiled form or list layout tree (`ARCHITECTURE.md` §7.4).
 *
 * `hidden` marks elements a tenant `view_patch` hid (reversible, unlike
 * removal); `field.label` is an element-level rename the form renderer
 * prefers over the field definition (issue #41). */
export type LayoutNode =
  | { tab: { id: string; label?: string; hidden?: boolean }; children?: LayoutNode[] }
  | {
      section: { id: string; label?: string; columns?: number; hidden?: boolean };
      children?: LayoutNode[];
    }
  | {
      field: { id: string; field: string; label?: string; hidden?: boolean };
      children?: LayoutNode[];
    }
  | {
      table: {
        id: string;
        default_sort_field?: string;
        default_sort_direction?: string;
        hidden?: boolean;
      };
      children?: LayoutNode[];
    }
  | {
      /**
       * A column of a list, or of the rows of the table field it stands below.
       * Only the rows of a table field use `width`; a list sizes its own columns.
       */
      column: { id: string; field: string; label?: string; width?: number; hidden?: boolean };
      children?: LayoutNode[];
    }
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
  /**
   * Plain (non-field) attachments section (`ARCHITECTURE.md` §20): when
   * true the form shows an attachments section even with no
   * `attachment`/`image` field. Absent on older backends (falsy).
   */
  has_attachments?: boolean;
  /**
   * Tree declaration (`ARCHITECTURE.md` §7): the entity is a
   * hierarchy whose rows link to their parent through `parent`; absent
   * on older backends and non-tree entities (falsy).
   */
  tree?: { parent: string; max_depth: number } | null;
  /** Submittable document with a Draft → Submitted → Cancelled lifecycle (§11). */
  is_submittable?: boolean;
  /**
   * The caller's entity-level rights (`GET /api/v1/meta/{entity}`,
   * issue #272): owner-blind role grants mirroring the lifecycle route
   * gate. Absent on older backends (treat as allowed) and in fixtures
   * that do not stub it.
   */
  caller_rights?: Record<string, boolean> | null;
  /**
   * Fields the caller reads but may not fill in, by their level; a column of
   * a table field as `lines.rate`. For new records and settings: about a saved
   * record its own rights answer says it.
   */
  caller_read_only_fields?: string[];
  /**
   * Effective workflow (`ARCHITECTURE.md` §16, issue #44): module
   * definition plus the tenant's `workflow` customization, or absent
   * when the entity has no approval flow.
   */
  workflow?: WorkflowDefinition | null;
  /**
   * Why the tenant's own workflow is invalid (null: it is not). The entity's
   * documents then cannot be submitted, cancelled or moved until an
   * administrator fixes it; `workflow` holds what is still readable.
   */
  workflow_problem?: string | null;
  /** Steps of the module's workflow that the tenant's own copy lacks; nothing stops without them. */
  workflow_offers?: WorkflowTransition[];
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
  /** With the 403 or 404 for a repeated write: it took effect, and its record is out of reach now. */
  went_through?: boolean;
  /** With a 410 to a repeated write: what the answer held that is no longer kept. */
  records?: RecordRef[];
  [key: string]: unknown;
}

export interface RecordRef {
  entity: string;
  id: string;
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
  /** Anonymizing a record removes the field's value. */
  personal_data: boolean;
  /** What a new record or row holds if it says nothing about the field. */
  default?: CustomFieldDefault | null;
}

export type CustomFieldDefault = string | number | boolean;

/** The values stored under a custom field name, whether the field exists or not (#482). */
export interface CustomFieldValues {
  /** Records with a value, cancelled documents included. */
  records: number;
  /** The type of the deleted field they come from; null while the field exists or if unknown. */
  deleted_type: string | null;
  /** They are being cleared in the background; `records` are left. */
  clearing: boolean;
  /** The deleted field held personal data. A new field that brings the values back does too. */
  personal_data: boolean;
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
  /** Left out, it is on if the field brings back values of one that had it on. */
  personal_data?: boolean;
  default?: CustomFieldDefault | null;
}

/** Payload for `PATCH /api/v1/meta/{entity}/custom-fields/{name}` (#13). What it leaves out stays. */
export interface CustomFieldPatch {
  label?: string;
  options?: string[] | null;
  required?: boolean;
  in_list_view?: boolean;
  in_filter?: boolean | null;
  help_text?: string | null;
  personal_data?: boolean;
  /** `null` removes the default. */
  default?: CustomFieldDefault | null;
}

/** One view operation in a `view_patch` (`ARCHITECTURE.md` §8, issue #41). */
export interface ViewOperation {
  op:
    | "insert_before"
    | "insert_after"
    | "insert_into"
    | "move"
    | "replace"
    | "hide"
    | "remove"
    | "set_props";
  ref: string;
  target?: string;
  position?: number | "start" | "end" | "before" | "after";
  props?: Record<string, unknown>;
  element?: LayoutNode;
}

/** The tenant's patch for one view (`GET /api/v1/meta/{entity}/view-patches`, #41). */
export interface ViewPatch {
  id: string;
  /** Short view name (`"form"`); `target` is the full view key. */
  view: string;
  target: string;
  operations: ViewOperation[];
  orphaned: boolean;
}

/** Payload for `POST /api/v1/meta/{entity}/view-patches` (#41). */
export interface ViewPatchCreate {
  view: string;
  operations: ViewOperation[];
}

/** Payload for `PATCH /api/v1/meta/{entity}/view-patches/{view}` (#41). */
export interface ViewPatchUpdate {
  operations: ViewOperation[];
}

/** One property override on a module-defined field (#41). */
export interface PropertyOverride {
  id: string;
  field: string;
  property: string;
  value: unknown;
  orphaned: boolean;
}

/** Payload for `POST /api/v1/meta/{entity}/property-overrides` (#41). */
export interface PropertyOverrideCreate {
  field: string;
  property: string;
  value: unknown;
}

/** One customization row in entity scope (`GET .../customizations`, #41). */
export interface CustomizationItem {
  id: string;
  kind: string;
  target: string;
  payload: Record<string, unknown>;
  orphaned: boolean;
  orphan_reason: string | null;
}

/** Preview of a view patch (`POST .../customizations/preview`, #41). */
export interface ViewPatchPreview {
  kind: "view_patch";
  view: string;
  target: string;
  view_type: string;
  layout: LayoutNode[];
}

/** Preview of a property override (`POST .../customizations/preview`, #41). */
export interface PropertyOverridePreview {
  kind: "property_override";
  field: string;
  property: string;
  value: unknown;
  compiled_field: Record<string, unknown>;
}

export type CustomizationPreview = ViewPatchPreview | PropertyOverridePreview | WorkflowPreview;

/** One workflow state (issue #44, `ARCHITECTURE.md` §16). */
export interface WorkflowState {
  /** What documents store and rules compare; people see `label`. */
  name: string;
  /** The name in the user's language, where it differs. */
  label?: string;
  docstatus: 0 | 1 | 2;
  style?: "neutral" | "info" | "success" | "warning" | "danger";
  /** Roles that may edit in this state; omitted means no workflow
   * restriction, an empty list locks the state to transitions only. */
  edit_roles?: string[] | null;
  /** Fields locked read-only while in this state. */
  read_only?: string[];
  /** Hours before `workflow.sla_breached` fires for a stuck document. */
  sla_hours?: number | null;
  /** Roles notified on entry (consumed by the notifications module). */
  notify_roles?: string[];
}

/** One workflow transition: `POST .../actions/{name}` (issue #44). */
export interface WorkflowTransition {
  name: string;
  /** The name in the user's language, where it differs. */
  label?: string;
  from: string;
  to: string;
  roles: string[];
  condition?: string | null;
  require_comment?: boolean;
  on_success?: string | null;
}

/** Effective workflow compiled into entity metadata (issue #44). */
export interface WorkflowDefinition {
  workflow: string;
  entity?: string | null;
  state_field: "workflow_state";
  states: WorkflowState[];
  transitions: WorkflowTransition[];
  initial_state: string;
}

/** Tenant workflow response (`GET/PUT /api/v1/meta/{entity}/workflow`). */
export interface WorkflowResponse {
  entity: string;
  workflow: WorkflowDefinition | null;
  base: WorkflowDefinition | null;
  customized: boolean;
  /** The tenant's workflow is invalid and blocks its documents; the reason says why. */
  orphaned: boolean;
  orphan_reason: string | null;
}

/** Preview of a tenant workflow (`POST .../customizations/preview`). */
export interface WorkflowPreview {
  kind: "workflow";
  workflow: WorkflowDefinition;
  base: WorkflowDefinition | null;
  ceiling: string;
}

/** One tenant membership from `GET /api/v1/session/tenants` (§15.1). */ export interface TenantMembership {
  id: string;
  name: string;
  slug: string;
  current: boolean;
  /** Nobody can work in a suspended tenant, nor switch to it. */
  status?: "active" | "suspended";
  /** The caller's default company in this tenant (issue #109); null or absent when unset. */
  default_company_id?: string | null;
  /** From the caller's profile, else from their company; null: the device's. */
  time_zone?: string | null;
}

/** One supported language from `GET /api/v1/meta/languages` (issue 254). */
export interface LanguageInfo {
  code: string;
  name: string;
  english_name: string;
  direction: "ltr" | "rtl";
  beta: boolean;
  pseudo: boolean;
}

/** Language registry plus tenant settings and resolution (issue 254). */
export interface LanguageList {
  languages: LanguageInfo[];
  default_language: string | null;
  allowed_languages: string[];
  current: string;
}

/** Tenant string overrides for one language (`GET /api/v1/meta/strings`). */
export interface TenantStrings {
  language: string;
  strings: Record<string, string>;
}

/** The tenant's language settings (`GET /api/v1/tenants/current`). */
export interface TenantLanguageSettings {
  id: string;
  name: string;
  slug: string;
  default_language: string | null;
  allowed_languages: string[] | null;
}

/** Tenant language settings edit (tenant admin only). */
export interface UpdateTenantLanguageInput {
  default_language?: string | null;
  allowed_languages?: string[] | null;
}

/** One tenant member from `GET /api/v1/users` (issue 215). */
export interface TenantUser {
  id: string;
  email: string | null;
  display_name: string | null;
  is_active: boolean;
  user_type: string;
  roles: string[];
  role_ids: string[];
  role_profiles: string[];
  role_profile_ids: string[];
  module_profiles: string[];
  module_profile_ids: string[];
  last_sign_in_at: string | null;
  member_since: string | null;
  deactivated_at: string | null;
}

/** Paginated member directory. */
export interface UserList {
  users: TenantUser[];
  total: number;
}

/** Filters for the member directory. */
export interface UserListOptions {
  search?: string;
  status?: "active" | "inactive" | "all";
  user_type?: "system" | "portal";
  limit?: number;
  offset?: number;
  signal?: AbortSignal;
}

/** Assignable roles and profiles for the invite dialog and editor. */
export interface UserAssignables {
  roles: { id: string; name: string }[];
  role_profiles: { id: string; name: string }[];
  module_profiles: { id: string; name: string }[];
}

/** Tenant Admin edit of a member (all fields optional). */
export interface UpdateUserInput {
  display_name?: string | null;
  user_type?: string;
  role_ids?: string[];
  role_profile_ids?: string[];
  module_profile_ids?: string[];
}

/** Invite a colleague (at least one role or a role profile). */
export interface InviteUserInput {
  email: string;
  role_ids?: string[];
  role_profile_id?: string | null;
  module_profile_id?: string | null;
  user_type?: string;
}

/** One invitation (tokens are never stored, so none is ever exposed). */
export interface Invitation {
  id: string;
  email: string;
  status: string;
  role_ids: string[];
  role_names: string[];
  role_profile_id: string | null;
  role_profile_name: string | null;
  module_profile_id: string | null;
  module_profile_name: string | null;
  user_type: string;
  email_sent: boolean;
  expires_at: string | null;
  created_at: string | null;
  accepted_at: string | null;
}

/** Tenant invitation list. */
export interface InvitationList {
  invitations: Invitation[];
  total: number;
}

/** One invitation awaiting the caller's own address. */
export interface PendingInvitation {
  invitation_id: string;
  tenant_id: string;
  tenant_name: string;
  tenant_slug: string;
  roles: string[];
  role_profile_name: string | null;
  user_type: string;
  expires_at: string | null;
  created_at: string | null;
}

/** One active session (device facts the Admin API cannot provide). */
export interface UserSession {
  session_id: string;
  created_at: string | null;
  refreshed_at: string | null;
  not_after: string | null;
  ip: string | null;
  user_agent: string | null;
}

/** A member's sessions plus last sign-in. */
export interface UserSessions {
  user_id: string;
  last_sign_in_at: string | null;
  sessions: UserSession[];
}

/** The caller's own profile and per-user settings. */
export interface UserProfile {
  id: string;
  email: string | null;
  display_name: string | null;
  user_type: string;
  roles: string[];
  language: string | null;
  time_zone: string | null;
  default_company_id: string | null;
  last_sign_in_at: string | null;
}

/** Self-service profile edit. */
export interface UpdateProfileInput {
  display_name?: string | null;
  language?: string | null;
  time_zone?: string | null;
  default_company_id?: string | null;
}
