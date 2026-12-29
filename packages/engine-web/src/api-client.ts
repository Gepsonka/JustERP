import { parseFeaturesResponse, type FeaturesResponse } from "./features.js";
import type {
  DisableResult,
  EnableResult,
  ModuleDetail,
  ModulePlan,
  ModuleSummary,
  PlatformJob,
  UninstallPreview,
} from "./modules.js";
import { deviceTimeZone } from "./moments.js";
import { parseNavigationResponse, type NavigationResponse } from "./navigation.js";
import { parseFrontendModulesResponse, type FrontendModulesResponse } from "./runtime-modules.js";
import type {
  CompiledView,
  ConflictDetails,
  CustomField,
  CustomFieldCreate,
  CustomFieldPatch,
  CustomFieldValues,
  CustomizationItem,
  CustomizationPreview,
  Document,
  EntityMeta,
  FieldValidationError,
  Invitation,
  InvitationList,
  InviteUserInput,
  LanguageList,
  ListResponse,
  PendingInvitation,
  PropertyOverride,
  PropertyOverrideCreate,
  TenantLanguageSettings,
  TenantMembership,
  TenantStrings,
  TenantUser,
  UpdateProfileInput,
  UpdateTenantLanguageInput,
  UpdateUserInput,
  UserAssignables,
  UserList,
  UserListOptions,
  UserProfile,
  UserSessions,
  ViewPatch,
  ViewPatchCreate,
  ViewPatchUpdate,
  WorkflowDefinition,
  WorkflowResponse,
} from "./types.js";

/**
 * Typed HTTP error for the generic resource and metadata APIs.
 * `fieldErrors` carries 400 `errors: [{ field, message }]`; `details`
 * carries 409 `details` (notably `current_version`). `detail` is the server's
 * own explanation in the reader's language, where `message` may only be the
 * title of the error ("Invalid request") or its field errors.
 */
/** The problem type of every 403 in a suspended tenant. */
export const TENANT_SUSPENDED = "tenant_suspended";

export class ApiError extends Error {
  readonly status: number;
  readonly fieldErrors: FieldValidationError[];
  readonly details: ConflictDetails | null;
  readonly detail: string | null;
  /** The stable name of the problem (`type` of the answer), such as `tenant_suspended`. */
  readonly type: string | null;

  constructor(
    status: number,
    message: string,
    options?: {
      fieldErrors?: FieldValidationError[];
      details?: ConflictDetails | null;
      detail?: string | null;
      type?: string | null;
    },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.fieldErrors = options?.fieldErrors ?? [];
    this.details = options?.details ?? null;
    this.detail = options?.detail ?? null;
    this.type = options?.type ?? null;
  }

  isNotFound(): boolean {
    return this.status === 404;
  }

  isConflict(): boolean {
    return this.status === 409;
  }

  isValidation(): boolean {
    return this.status === 400;
  }

  isTenantSuspended(): boolean {
    return this.type === TENANT_SUSPENDED;
  }

  isForbidden(): boolean {
    return this.status === 403;
  }
}

export interface ApiClientOptions {
  baseUrl: string;
  getToken: () => string | undefined | null;
  /**
   * The shell's current render language (issue #64). Sent as
   * `Accept-Language` so server-resolved labels/errors follow the language
   * the user picked even when the browser default differs.
   */
  getLanguage?: () => string | undefined | null;
  /**
   * Called when the API refuses the token it was sent: resolves to a newer
   * one, or null when there is none. The request is then sent once more; a
   * refused request was never carried out, so that is safe for writes too.
   *
   * The newer token must be for the same user and tenant, or the request
   * would be carried out where it does not belong. When it is not, reject:
   * the request fails with that error, and nobody is signed out.
   */
  renewToken?: (refused: string, isWrite: boolean) => Promise<string | null>;
  /**
   * Called when an answer says that the tenant is suspended, whatever was asked,
   * with the token it was asked with: the session may have moved on since.
   */
  onTenantSuspended?: (refused: string) => void;
  /**
   * Waits, with the token a read was refused with, until the suspended tenant is
   * reopened; false when there is nothing to wait for (any more). The read is
   * then asked again, so a page that stays open never falls into its error view.
   */
  whenReopened?: (refused: string) => Promise<boolean>;
  /** Called when the API still answers 401, so the shell can sign out. */
  onUnauthorized?: () => void;
}

export interface EtagResult<T> {
  data: T;
  /** Response ETag (`null` when the server sent none). */
  etag: string | null;
  /** True when the server answered 304 and `data` is the cached copy. */
  notModified: boolean;
}

export interface ListParams {
  filters?: Record<string, unknown> | string;
  fields?: string;
  order_by?: string;
  limit?: number;
  cursor?: string;
  signal?: AbortSignal;
}

export interface RequestOptions {
  signal?: AbortSignal;
  /**
   * A 401 still rejects, but skips the global sign-out redirect (issue
   * #109): auxiliary boot reads (theme, branding) degrade to tenant
   * defaults instead of bouncing the shell. The session-owning queries
   * keep the loud default, so a truly dead token still signs out.
   */
  silentUnauthorized?: boolean;
}

/** Answer of `GET /api/v1/resource/{entity}/{id}/rights`. */
export interface DocumentRights {
  write: boolean;
  /** Fields the caller reads but may not change, by their level; a column as `lines.rate`. */
  read_only_fields: string[];
}

export interface WriteOptions {
  /** Repeating the write with the same key takes effect once; see `RepeatSafeWrite`. */
  idempotencyKey?: string;
}

function keyHeader(options: WriteOptions | undefined): Record<string, string> {
  return options?.idempotencyKey === undefined ? {} : { "Idempotency-Key": options.idempotencyKey };
}

/**
 * One idempotency key per user-confirmed action (issue #272): the
 * caller keeps the same key across retries of one attempt so a replay
 * after a network failure replays instead of double-submitting.
 */
export function newIdempotencyKey(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return `action-${Date.now()}-${Math.floor(Math.random() * 1_000_000_000)}`;
  }
}

/** Query string for the member directory (search, filters, paging). */
function userListQuery(options?: UserListOptions): string {
  const params = new URLSearchParams();
  if (options?.search !== undefined && options.search !== "") {
    params.set("search", options.search);
  }
  if (options?.status !== undefined) params.set("status", options.status);
  if (options?.user_type !== undefined) params.set("user_type", options.user_type);
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.offset !== undefined) params.set("offset", String(options.offset));
  const query = params.toString();
  return query === "" ? "" : `?${query}`;
}

/** Options for the invitation list. */
export interface InvitationListOptions {
  status?: "pending" | "accepted" | "revoked" | "expired";
  signal?: AbortSignal;
}

/** Grouped aggregation (`GET /api/v1/resource/{entity}/aggregate`, #178). */
export interface AggregateParams {
  group_by: string;
  measure?: "count" | "sum" | "avg" | "min" | "max";
  field?: string;
  bucket?: "day" | "week" | "month" | "year";
  limit?: number;
  filters?: Record<string, unknown> | string;
  signal?: AbortSignal;
}

/**
 * Tenant theme (issue 109, `ARCHITECTURE.md` §17.7): the override plus
 * the compiled CSS the app injects into one `<style>`.
 */
export interface TenantTheme {
  id: string;
  name: string;
  override: Record<string, unknown> | null;
  css: string;
  etag: string;
  /** Resolved company for company endpoints; absent on tenant endpoints. */
  company_id?: string | null;
  /** The company's stored layer; null when it inherits the tenant theme. */
  company_layer?: Record<string, unknown> | null;
}

/** One brand file (issue 109): metadata plus the content URL. */
export interface BrandAsset {
  media_type: string;
  byte_size: number;
  updated_at: string;
  url: string;
}

/** Tenant brand files; null where nothing is uploaded. */
export interface Branding {
  logo: BrandAsset | null;
  favicon: BrandAsset | null;
}

/** Company brand files over the tenant files they fall back to. */
export interface CompanyBranding {
  company_id: string;
  company: Branding;
  tenant: Branding;
}

/** Light / dark / system theme mode preference (issue 109). */
export type ThemeMode = "light" | "dark" | "system";

/** One aggregate group: raw key, display label and reduced value. */
export interface AggregateGroup {
  key: string | null;
  label: string;
  value: number;
  /** True only for the folded tail group (`key` `"__other__"`). */
  other?: boolean;
  /** Amounts only: a key has one group per currency; `null` holds documents without one. */
  currency?: string | null;
}

/**
 * Role and access management (issue #92, slice 2). Shapes mirror
 * `apps/api/src/erp_api/access.py`; every route needs an admin role
 * (Tenant Admin, Administrator or System Manager) and is tenant-scoped.
 */
export interface AccessRole {
  id: string;
  name: string;
  description: string | null;
  desk_access: boolean;
  standard: boolean;
  member_count: number;
  created_at: string;
}

export interface AccessMember {
  id: string;
  label: string;
}

export interface TenantMember extends AccessMember {
  roles: string[];
}

export interface RoleProfile {
  id: string;
  name: string;
  description: string | null;
  roles: string[];
  member_count: number;
  members?: AccessMember[];
}

export interface ModuleProfile {
  id: string;
  name: string;
  description: string | null;
  blocked_modules: string[];
  member_count: number;
  members?: AccessMember[];
}

export interface UserPermission {
  id: string;
  user_id: string;
  entity_key: string;
  value: string;
  apply_to_all: boolean;
  entities: string[];
  is_default: boolean;
  created_at: string;
}

/** What a service account may do with one record type. */
export interface ServiceAccountScope {
  entity: string;
  actions: string[];
  field_levels: number[];
}

/** The only records of one type a service account works with. */
export interface ServiceAccountLimit {
  entity: string;
  values: string[];
}

/** A secret that works now; the secret itself is never sent again. */
export interface ServiceAccountSecret {
  id: string;
  hint: string;
  created_at: string;
  created_by: string | null;
  created_by_name: string | null;
  /** Whoever issued it is deactivated or deleted. */
  created_by_left: boolean;
  /** Like {@link ServiceAccount.not_in_effect}, because of whoever issued the secret. */
  not_in_effect: Record<string, string[]>;
  expires_at: string | null;
  last_used_at: string | null;
}

export interface ServiceAccount {
  id: string;
  user_id: string;
  name: string;
  description: string | null;
  enabled: boolean;
  scopes: ServiceAccountScope[];
  limits: ServiceAccountLimit[];
  granted_by: string | null;
  granted_by_name: string | null;
  /** Whoever answers for the scopes is deactivated or deleted. */
  granted_by_left: boolean;
  /** Per record type, what the scopes name but whoever answers for them may not do. */
  not_in_effect: Record<string, string[]>;
  secrets: ServiceAccountSecret[];
  created_at: string;
  version: number;
}

/** What an administrator sets on a service account. */
export interface ServiceAccountInput {
  name: string;
  description: string | null;
  scopes: ServiceAccountScope[];
  limits: ServiceAccountLimit[];
}

/** The only answer that carries the secret: show it once and forget it. */
export interface IssuedServiceAccountSecret {
  id: string;
  client_id: string;
  client_secret: string;
  expires_at: string | null;
}

/** A record type and what the caller may give a service account on it. */
export interface ServiceAccountRecordType {
  entity: string;
  module: string;
  module_label: string;
  label: string;
  actions: string[];
  field_levels: number[];
  /** Record types it links to: a limit on one of them narrows this type too. */
  links: string[];
}

export interface UserPermissionBulkResult {
  created: number;
  updated: number;
}

export interface RightsCell {
  role: string;
  permlevel: number;
  if_owner: boolean;
  /** Module default grant (`null` when the module grants no row). */
  module: Record<string, boolean> | null;
  /** Tenant override (`null` when the tenant follows the default). */
  tenant: Record<string, boolean> | null;
  effective: Record<string, boolean>;
}

export interface RightsMatrix {
  entity: string;
  rights: string[];
  roles: AccessRole[];
  cells: RightsCell[];
}

export interface InspectorLayer {
  layer: string;
  effect: string;
  detail: Record<string, unknown>;
}

export interface InspectorResult {
  user_id: string;
  entity_key: string;
  right: string;
  document_id: string | null;
  allowed: boolean;
  layers: InspectorLayer[];
}

export interface DocShare {
  id: string;
  entity_key: string;
  document_id: string;
  shared_with_user_id: string | null;
  can_write: boolean;
  can_submit: boolean;
  can_share: boolean;
  created_by: string | null;
  created_at: string;
}

/** Aggregate response: ordered groups plus the whole-query total. */
export interface AggregateResponse {
  groups: AggregateGroup[];
  /** `null` when the amounts are in several currencies: `totals` has one for each. */
  total: number | null;
  totals?: { currency: string | null; value: number }[];
}

/** One row of the link autocomplete (`GET /api/v1/resource/{entity}/search`). */
export interface LinkSearchItem {
  id: string;
  name?: string | null;
  [field: string]: unknown;
}

/** Autocomplete payload: only `id`, `name` and readable title/search fields. */
export interface LinkSearchResult {
  items: LinkSearchItem[];
}

/** One timeline item (`GET /api/v1/resource/{entity}/{id}/timeline`, §19). */
export interface TimelineChange {
  field: string;
  label: string;
  old: unknown;
  new: unknown;
}

export interface TimelineItem {
  id: string;
  kind:
    | "created"
    | "updated"
    | "submitted"
    | "cancelled"
    | "amended"
    | "deleted"
    | "system"
    | "comment";
  action: string;
  actor: { id: string | null; label?: string | null };
  at: string;
  changes?: TimelineChange[];
  child?: { entity: string; field: string; id: string | null };
  /** Comment items only. */
  body?: string;
  mentions?: string[];
  edited?: boolean;
  edited_at?: string | null;
  deleted?: boolean;
}

/** Keyset page of timeline items; `next_cursor` ends the feed. */
export interface TimelineResponse {
  items: TimelineItem[];
  next_cursor: string | null;
}

/** One comment (`GET/POST .../comments`, §20). */
export interface CommentItem {
  id: string;
  author: { id: string | null; label?: string | null };
  at: string;
  edited: boolean;
  edited_at: string | null;
  body: string;
  mentions: string[];
}

export interface CommentListResponse {
  items: CommentItem[];
  next_cursor: string | null;
}

/** One mentionable member (`GET .../mentionable`, §20). */
export interface MentionableItem {
  id: string;
  label: string;
}

/**
 * One file on a document (`ARCHITECTURE.md` §20). Responses never carry
 * storage keys, bucket names or internal URLs — only short-lived presigned
 * URLs minted per request. `attached_at` is the finalize time (ISO).
 */
export interface AttachmentItem {
  id: string;
  entity: string;
  parent_id: string | null;
  field_name: string | null;
  filename: string;
  content_type: string;
  size: number;
  checksum_sha256: string | null;
  status: string;
  uploaded_by: string | null;
  attached_at: string | null;
  /** Present on list/get responses; fresh per request. */
  download_url?: string;
  /** Seconds the URLs stay valid. */
  expires_in?: number;
}

export interface AttachmentListResponse {
  items: AttachmentItem[];
}

/** Created by `requestAttachmentUpload`: id plus the browser's PUT target. */
export interface RequestUploadResponse {
  id: string;
  status: string;
  upload_url: string;
  expires_in: number;
  filename: string;
}

export interface SearchLinksOptions {
  /** Search text (`q`). Empty or blank returns no rows. */
  query?: string;
  /** Page size (server clamps to 1–50). */
  limit?: number;
  signal?: AbortSignal;
}

function errorMessage(body: unknown, fallback: string): string {
  if (typeof body === "object" && body !== null) {
    const record = body as Record<string, unknown>;
    if (typeof record.title === "string" && record.title.length > 0) {
      return record.title;
    }
    if (typeof record.message === "string" && record.message.length > 0) {
      return record.message;
    }
    // FastAPI `HTTPException` serializes as `{ detail }` (notably the
    // tenant-switch 401 for non-members).
    if (typeof record.detail === "string" && record.detail.length > 0) {
      return record.detail;
    }
  }
  return fallback;
}

function fieldErrorsFrom(body: unknown): FieldValidationError[] {
  if (typeof body !== "object" || body === null) return [];
  const errors = (body as Record<string, unknown>).errors;
  if (!Array.isArray(errors)) return [];
  return errors.flatMap((entry): FieldValidationError[] => {
    if (typeof entry !== "object" || entry === null) return [];
    const record = entry as Record<string, unknown>;
    if (typeof record.field !== "string" || typeof record.message !== "string") return [];
    return [{ field: record.field, message: record.message }];
  });
}

function detailFrom(body: unknown): string | null {
  if (typeof body !== "object" || body === null) return null;
  const detail = (body as Record<string, unknown>).detail;
  return typeof detail === "string" && detail !== "" ? detail : null;
}

function typeFrom(body: unknown): string | null {
  if (typeof body !== "object" || body === null) return null;
  const type = (body as Record<string, unknown>).type;
  return typeof type === "string" ? type : null;
}

function detailsFrom(body: unknown): ConflictDetails | null {
  if (typeof body !== "object" || body === null) return null;
  const details = (body as Record<string, unknown>).details;
  if (typeof details !== "object" || details === null) return null;
  return details as ConflictDetails;
}

/** Whether a path stays on the app's origin, as the browser would resolve it. */
function isOwnPath(path: string): boolean {
  const own = "http://app.invalid";
  return path.startsWith("/") && new URL(path, own).origin === own;
}

/**
 * What a response says, `null` when it says nothing. One that breaks off, or is
 * not the API's at all, throws like a lost connection: whoever takes half an
 * answer to a write for a success sends the next one with a new key, and it is
 * done twice (issue #421). So does an empty success, which is a 204 or got lost.
 * Only a refusal by a gateway, with a page of its own or none, has nothing to tell.
 */
export async function readAnswer(response: Response): Promise<unknown> {
  // It never has a body, though the API names JSON as its type.
  if (response.status === 204) return null;
  const text = await response.text();
  const isJson = response.headers.get("content-type")?.includes("json") === true;
  try {
    return JSON.parse(text) as unknown;
  } catch (caught) {
    if (!response.ok && !isJson) return null;
    throw new Error("The server's answer could not be read", { cause: caught });
  }
}

/** A refusal of a module route as an `ApiError` carrying what the server said. */
export async function moduleRouteError(response: Response): Promise<ApiError> {
  const { status } = response;
  if (status === 401) return new ApiError(401, "Session expired — please sign in again");
  const body = await readAnswer(response);
  const fieldErrors = fieldErrorsFrom(body);
  const detail = detailFrom(body);
  const fields = fieldErrors.map((item) => `${item.field}: ${item.message}`).join("; ");
  // The detail says what happened, the fields say where; the title only names
  // the kind of problem.
  const message =
    detail !== null && fields !== ""
      ? `${detail} (${fields})`
      : (detail ?? (fields || errorMessage(body, `Request failed: ${status}`)));
  return new ApiError(status, message, {
    fieldErrors,
    details: detailsFrom(body),
    detail,
    type: typeFrom(body),
  });
}

/** Longest pause before a request that collided with another is sent again. */
const COLLISION_PAUSE_MS = 300;

/**
 * Two writes at the same moment: the database undid this one and the API says
 * so with `details.retryable`. That is nobody's change to look at, so it is
 * sent once more, after a random pause that keeps the two apart.
 */
async function attemptAgainAfterCollision(attempt: () => Promise<Response>): Promise<Response> {
  const res = await attempt();
  if (res.status !== 409) return res;
  const body: unknown = await res
    .clone()
    .json()
    .catch(() => null);
  if (detailsFrom(body)?.retryable !== true) return res;
  await new Promise((resolve) => setTimeout(resolve, Math.random() * COLLISION_PAUSE_MS));
  return attempt();
}

/**
 * Typed client for the generic metadata and resource APIs
 * (`ARCHITECTURE.md` §12). The access token is attached per request;
 * a 401 notifies `onUnauthorized` once so the auth shell can sign out.
 * Calls that degrade instead — auxiliary boot reads like the tenant
 * theme or brand files (issue #109) — pass `silentUnauthorized` (on
 * `RequestOptions` for `request()`-based calls, on the call options for
 * the raw ETag `fetch` calls) to skip the sign-out while still rejecting
 * with an `ApiError`, so a stale or foreign token never bounces the
 * shell. The session-owning queries keep the loud default, so a truly
 * dead token still signs out. A 409 carries version-conflict `details`
 * (`current_version`), a duplicate-violation `errors: [{ field, code:
 * "duplicate", message }]` (plus `details.field`), or both shapes at
 * once — `fieldErrors` is populated whenever the `errors[]` envelope is
 * present so forms can map duplicates onto fields and reserve the
 * "changed by someone else" banner for version conflicts only.
 */
export function createApiClient(opts: ApiClientOptions) {
  /** The reader's language, and the device's time zone for whoever has set none. */
  function readerHeaders(): Record<string, string> {
    const language = opts.getLanguage?.();
    return {
      "time-zone": deviceTimeZone(),
      ...(language !== undefined && language !== null && language.trim() !== ""
        ? { "accept-language": language }
        : {}),
    };
  }

  async function send(
    path: string,
    init: Omit<RequestInit, "headers"> & { headers: Record<string, string> },
  ): Promise<Response> {
    const isWrite = init.method !== undefined && init.method !== "GET";
    const attempt = (token: string): Promise<Response> =>
      fetch(`${opts.baseUrl}${path}`, {
        ...init,
        headers: {
          ...(token.length > 0 ? { authorization: `Bearer ${token}` } : {}),
          ...init.headers,
        },
      });
    /** Reports a suspended tenant; a write gets the answer as it is. */
    const noted = async (res: Response, token: string): Promise<Response> => {
      // A refused switch is about the other tenant, not the caller's own.
      if (res.status === 403 && !path.endsWith("/switch-tenant")) {
        const body: unknown = await res
          .clone()
          .json()
          .catch(() => null);
        if (typeFrom(body) === TENANT_SUSPENDED) {
          opts.onTenantSuspended?.(token);
          if (!isWrite && (await opts.whenReopened?.(token)) === true) return send(path, init);
        }
      }
      return res;
    };
    const token = opts.getToken() ?? "";
    const res = await attemptAgainAfterCollision(() => attempt(token));
    if (res.status !== 401 || token === "" || opts.renewToken === undefined) {
      return noted(res, token);
    }
    const renewed = await opts.renewToken(token, isWrite);
    return renewed === null || renewed === token
      ? res
      : noted(await attemptAgainAfterCollision(() => attempt(renewed)), renewed);
  }

  async function request<T>(
    path: string,
    // Plain-object headers only: they are spread into the merged header
    // object below, which would silently drop a `Headers` instance or a
    // tuple list.
    init?: Omit<RequestInit, "headers"> & { headers?: Record<string, string> },
    options?: { silentUnauthorized?: boolean },
  ): Promise<T> {
    const hasBody = init?.body !== undefined;
    // FormData sets its own multipart boundary: never force JSON on it.
    const isForm = typeof FormData !== "undefined" && init?.body instanceof FormData;
    const res = await send(path, {
      ...init,
      headers: {
        ...readerHeaders(),
        ...(hasBody && !isForm ? { "content-type": "application/json" } : {}),
        ...init?.headers,
      },
    });
    if (res.status === 401) {
      // `silentUnauthorized` (issue #109) skips the global sign-out for
      // calls that degrade instead (auxiliary boot reads); every other
      // 401 signs the shell out. The server message wins when present so
      // tenant switching still explains itself.
      if (options?.silentUnauthorized === true) {
        const body = await readAnswer(res);
        throw new ApiError(401, errorMessage(body, "Session expired — please sign in again"));
      }
      opts.onUnauthorized?.();
      throw new ApiError(401, "Session expired — please sign in again");
    }
    if (res.status === 404) {
      const body = await readAnswer(res);
      throw new ApiError(404, "Not found (may be another tenant's record)", {
        details: detailsFrom(body),
        detail: detailFrom(body),
      });
    }
    if (res.status === 403) {
      const body = await readAnswer(res);
      throw new ApiError(403, errorMessage(body, "Request failed: 403"), {
        details: detailsFrom(body),
        detail: detailFrom(body),
        type: typeFrom(body),
      });
    }
    if (res.status === 409) {
      const body = await readAnswer(res);
      const fieldErrors = fieldErrorsFrom(body);
      const message =
        fieldErrors.length > 0
          ? fieldErrors.map((item) => `${item.field}: ${item.message}`).join("; ")
          : errorMessage(body, "Conflict — reload and retry");
      throw new ApiError(409, message, {
        fieldErrors,
        details: detailsFrom(body),
        detail: detailFrom(body),
      });
    }
    if (res.status === 400) {
      const body = await readAnswer(res);
      const fieldErrors = fieldErrorsFrom(body);
      const message =
        fieldErrors.length > 0
          ? fieldErrors.map((item) => `${item.field}: ${item.message}`).join("; ")
          : errorMessage(body, `Request failed: ${res.status}`);
      throw new ApiError(400, message, { fieldErrors, detail: detailFrom(body) });
    }
    if (!res.ok) {
      // 422, 5xx and friends: surface the server title so the form can
      // show it (issue #272); only a real network failure (no response)
      // gets the retry treatment. A 422 may name the fields it is about,
      // and a 410 the records.
      const body = await readAnswer(res);
      throw new ApiError(res.status, errorMessage(body, `Request failed: ${res.status}`), {
        fieldErrors: fieldErrorsFrom(body),
        details: detailsFrom(body),
        detail: detailFrom(body),
      });
    }
    return (await readAnswer(res)) as T;
  }

  function searchParams(params: ListParams): string {
    const query = new URLSearchParams();
    if (params.filters !== undefined) {
      query.set(
        "filters",
        typeof params.filters === "string" ? params.filters : JSON.stringify(params.filters),
      );
    }
    if (params.fields !== undefined) query.set("fields", params.fields);
    if (params.order_by !== undefined) query.set("order_by", params.order_by);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.cursor !== undefined) query.set("cursor", params.cursor);
    const text = query.toString();
    return text.length > 0 ? `?${text}` : "";
  }

  /**
   * Shared ETag theme fetch (issue 109): one implementation behind
   * `getTheme` and `getCompanyTheme` so the two can never drift.
   * `silentUnauthorized` (uniform with branding) skips the global
   * sign-out redirect on 401; loud by default.
   */
  const fetchTheme = async (
    path: string,
    options?: {
      etag?: string | null;
      signal?: AbortSignal;
      silentUnauthorized?: boolean;
    },
  ): Promise<EtagResult<TenantTheme>> => {
    const res = await send(path, {
      signal: options?.signal,
      headers: {
        ...readerHeaders(),
        ...(options?.etag !== undefined && options.etag !== null
          ? { "if-none-match": options.etag }
          : {}),
      },
    });
    if (res.status === 304) {
      return { data: null as never, etag: options?.etag ?? null, notModified: true };
    }
    if (res.status === 401) {
      if (options?.silentUnauthorized === true) {
        const body = await readAnswer(res);
        throw new ApiError(401, errorMessage(body, "Session expired — please sign in again"));
      }
      opts.onUnauthorized?.();
      throw new ApiError(401, "Session expired — please sign in again");
    }
    if (res.status === 404) throw new ApiError(404, "Not found (may be another tenant's record)");
    if (res.status === 403) {
      const body = await readAnswer(res);
      throw new ApiError(403, errorMessage(body, "Request failed: 403"));
    }
    if (!res.ok) throw new ApiError(res.status, `Request failed: ${res.status}`);
    const data = (await readAnswer(res)) as TenantTheme;
    // The body is cast, not parsed: keep the fallback for a server that omits `etag`.
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition
    return { data, etag: res.headers.get("etag") ?? data.etag ?? null, notModified: false };
  };

  return {
    /**
     * A module's own route with this session's token, renewed and given up
     * on like every other request. Answers with any status; module pages use
     * the helpers in `module-request.ts`, which call this.
     */
    sendModuleRequest: async (path: string, init: RequestInit = {}): Promise<Response> => {
      // The token never leaves the app's own origin. The path stays out of
      // the message: it may be a presigned link, which is a secret.
      if (!isOwnPath(path)) {
        throw new Error("A module request takes a path on the app's own origin, starting with /");
      }
      const headers = Object.fromEntries(new Headers(init.headers));
      if (typeof init.body === "string") headers["content-type"] ??= "application/json";
      const res = await send(path, { ...init, headers: { ...readerHeaders(), ...headers } });
      if (res.status === 401) opts.onUnauthorized?.();
      return res;
    },

    getMe: (): Promise<{
      user_id: string;
      tenant_id: string;
      roles: string[];
      platform_admin: boolean;
      /** The tenant this person last chose and has been put out of since. */
      left_tenant?: string | null;
    }> =>
      request<{
        user_id: string;
        tenant_id: string;
        roles: string[];
        platform_admin: boolean;
        left_tenant?: string | null;
      }>("/api/v1/me"),

    /**
     * Shell navigation for the tenant's enabled modules
     * (`ARCHITECTURE.md` §12, §17.5). Throws 404 when the backend does
     * not serve the endpoint yet — the shell falls back to registry
     * navigation then. A 200 with an invalid shape throws: an empty
     * shell would hide that backend bug.
     */
    getNavigation: async (options?: RequestOptions): Promise<NavigationResponse> => {
      const payload = await request<unknown>("/api/v1/meta/navigation", {
        signal: options?.signal,
      });
      return parseNavigationResponse(payload);
    },

    /**
     * Per-tenant feature verdicts (`ARCHITECTURE.md` §9.12): every
     * feature the build provides with its availability. The shell writes
     * the available ids into the feature store and the registry's
     * feature filter; `useFeature` / `<IfFeature>` read them. A 200
     * with an invalid shape throws: silently gating everything off
     * would hide that backend bug.
     */
    listFeatures: async (options?: RequestOptions): Promise<FeaturesResponse> => {
      const payload = await request<unknown>("/api/v1/meta/features", {
        signal: options?.signal,
      });
      return parseFeaturesResponse(payload);
    },

    /**
     * Enabled runtime frontend modules for the tenant
     * (`ARCHITECTURE.md` §17.5, Phase 2): entry URL, SRI hash and
     * version per module plus the bundle trust config. A 404 (older
     * backend) resolves to an empty module list; a 200 with an invalid
     * shape throws, and the shell reports it.
     */
    getFrontendModules: async (options?: RequestOptions): Promise<FrontendModulesResponse> => {
      const empty: FrontendModulesResponse = {
        modules: [],
        signing: { required: false, key_id: null, public_key: null },
      };
      let raw: unknown;
      try {
        raw = await request<unknown>("/api/v1/meta/frontend-modules", {
          signal: options?.signal,
        });
      } catch (caught) {
        if (caught instanceof ApiError && caught.isNotFound()) return empty;
        throw caught;
      }
      // An answer that cannot be read is an error: taken for an empty list, it hid for weeks
      // that no signed module loaded.
      return parseFrontendModulesResponse(raw);
    },

    /**
     * Switch the active tenant (`ARCHITECTURE.md` §15.1). Resolves with
     * no body (204); the caller must then refresh the auth session so
     * the next JWT carries the new `tenant_id` claim. A 403 means "not a
     * member of that tenant" and never signs the still-valid session out.
     */
    switchTenant: (tenantId: string): Promise<void> =>
      request<undefined>(
        "/api/v1/session/switch-tenant",
        {
          method: "POST",
          body: JSON.stringify({ tenant_id: tenantId }),
        },
        { silentUnauthorized: true },
      ),

    /**
     * The caller's tenant memberships for the switcher (`ARCHITECTURE.md`
     * §15.1): tenant id, name and slug, plus which one is active.
     */
    listTenants: (): Promise<TenantMembership[]> =>
      request<TenantMembership[]>("/api/v1/session/tenants"),

    /**
     * The tenant's custom fields for one entity (#13): the admin dialog
     * lists them, and the compiled metadata merges them into the entity.
     */
    listCustomFields: (entity: string): Promise<CustomField[]> =>
      request<CustomField[]>(`/api/v1/meta/${entity}/custom-fields`),

    /** Add one tenant custom field (#13); 400 carries `fieldErrors`. */
    createCustomField: (entity: string, payload: CustomFieldCreate): Promise<CustomField> =>
      request<CustomField>(`/api/v1/meta/${entity}/custom-fields`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Update a custom field; type and name are immutable (#13). */
    updateCustomField: (
      entity: string,
      name: string,
      patch: CustomFieldPatch,
    ): Promise<CustomField> =>
      request<CustomField>(`/api/v1/meta/${entity}/custom-fields/${name}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      }),

    /** How many records have a value under a custom field name (#482). */
    customFieldValues: (
      entity: string,
      name: string,
      options?: { signal?: AbortSignal },
    ): Promise<CustomFieldValues> =>
      request<CustomFieldValues>(`/api/v1/meta/${entity}/custom-fields/${name}/values`, {
        signal: options?.signal,
      }),

    /**
     * Remove the values of a deleted custom field for good (#482). `records` is
     * the number the user confirmed; 409 when it changed.
     */
    clearCustomFieldValues: (
      entity: string,
      name: string,
      records: number,
    ): Promise<CustomFieldValues> =>
      request<CustomFieldValues>(`/api/v1/meta/${entity}/custom-fields/${name}/clear-values`, {
        method: "POST",
        body: JSON.stringify({ records }),
      }),

    /** Deactivate a custom field; stored values stay in the JSONB (#13). */
    deleteCustomField: (entity: string, name: string): Promise<void> =>
      request<undefined>(`/api/v1/meta/${entity}/custom-fields/${name}`, {
        method: "DELETE",
      }),

    /**
     * Tenant theme (issue 109, `ARCHITECTURE.md` §17.7): the override
     * plus the compiled CSS the app injects into one `<style>`. A 304
     * reuses the cached copy; the ETag travels in the header and the
     * body so the loader can key its `localStorage` cache on it. Pass
     * `silentUnauthorized` (like branding) and a 401 rejects without
     * the sign-out redirect; the loader degrades to the cached or
     * built-in theme. Loud by default: an expired token still signs out
     * through the session-owning reads.
     */
    getTheme: (options?: {
      etag?: string | null;
      signal?: AbortSignal;
      silentUnauthorized?: boolean;
    }): Promise<EtagResult<TenantTheme>> => fetchTheme("/api/v1/meta/theme", options),

    /**
     * Save the tenant theme override (issue 109, Tenant Admin only).
     * A 400 carries every grammar and contrast issue at once in
     * `fieldErrors`, so the editor can list them all.
     */
    putTheme: (override: Record<string, unknown>): Promise<TenantTheme> =>
      request<TenantTheme>("/api/v1/meta/theme", {
        method: "PUT",
        body: JSON.stringify(override),
      }),

    /** Reset the tenant theme to the built-in default (Tenant Admin only). */
    deleteTheme: (): Promise<void> =>
      request<undefined>("/api/v1/meta/theme", {
        method: "DELETE",
      }),

    /**
     * A company's effective theme (issue 109): the company layer merged
     * over the tenant theme, with the same CSS the loader injects. A 304
     * reuses the cached copy. `company_layer` is the stored layer the
     * editor edits (null when the company inherits the tenant theme).
     * Same `silentUnauthorized` contract as getTheme.
     */
    getCompanyTheme: (
      companyId: string,
      options?: {
        etag?: string | null;
        signal?: AbortSignal;
        silentUnauthorized?: boolean;
      },
    ): Promise<EtagResult<TenantTheme>> =>
      fetchTheme(`/api/v1/meta/theme/companies/${companyId}`, options),

    /**
     * Save a company's theme layer (issue 109, Tenant Admin only). The
     * server validates the merged theme, so a 400 lists every grammar
     * and contrast issue on what the company's users would actually see.
     */
    putCompanyTheme: (companyId: string, override: Record<string, unknown>): Promise<TenantTheme> =>
      request<TenantTheme>(`/api/v1/meta/theme/companies/${companyId}`, {
        method: "PUT",
        body: JSON.stringify(override),
      }),

    /** Reset a company to the tenant theme (Tenant Admin only). */
    deleteCompanyTheme: (companyId: string): Promise<void> =>
      request<undefined>(`/api/v1/meta/theme/companies/${companyId}`, {
        method: "DELETE",
      }),

    /**
     * Brand files (issue 109): the tenant logo and favicon, null where
     * nothing is uploaded. `url` serves the bytes with an ETag. A 401
     * degrades to no brand (never a sign-out redirect): the shell owns
     * auth, this hook only paints.
     */
    getBranding: (options?: RequestOptions): Promise<Branding> =>
      request<Branding>(
        "/api/v1/meta/branding",
        { signal: options?.signal },
        { silentUnauthorized: options?.silentUnauthorized },
      ),

    /** Company brand files over the tenant files they fall back to. */
    getCompanyBranding: (companyId: string, options?: RequestOptions): Promise<CompanyBranding> =>
      request<CompanyBranding>(
        `/api/v1/meta/branding/companies/${companyId}`,
        { signal: options?.signal },
        { silentUnauthorized: options?.silentUnauthorized },
      ),

    /**
     * Upload a brand file (Tenant Admin only). `kind` is `logo` or
     * `favicon`; the server sniffs the bytes (PNG/JPEG/WebP/ICO, raster
     * only — SVG is refused) and size/dimension-caps them, so a wrong
     * client MIME or a lying filename never stores a bad file.
     */
    putBrandAsset: (kind: "logo" | "favicon", file: File): Promise<BrandAsset> => {
      const form = new FormData();
      form.append("file", file);
      return request<BrandAsset>(`/api/v1/meta/branding/${kind}`, {
        method: "PUT",
        body: form,
      });
    },

    /** Remove a brand file (Tenant Admin only). */
    deleteBrandAsset: (kind: "logo" | "favicon"): Promise<void> =>
      request<undefined>(`/api/v1/meta/branding/${kind}`, {
        method: "DELETE",
      }),

    /** Upload a company's brand file (Tenant Admin only). */
    putCompanyBrandAsset: (
      companyId: string,
      kind: "logo" | "favicon",
      file: File,
    ): Promise<BrandAsset> => {
      const form = new FormData();
      form.append("file", file);
      return request<BrandAsset>(`/api/v1/meta/branding/companies/${companyId}/${kind}`, {
        method: "PUT",
        body: form,
      });
    },

    /** Remove a company's brand file (Tenant Admin only). */
    deleteCompanyBrandAsset: (companyId: string, kind: "logo" | "favicon"): Promise<void> =>
      request<undefined>(`/api/v1/meta/branding/companies/${companyId}/${kind}`, {
        method: "DELETE",
      }),

    /**
     * Brand file bytes (issue 109): `<img>` and `<link rel="icon">`
     * cannot send an Authorization header, so the shell fetches the bytes
     * with the token and shows a blob URL instead of pointing the element
     * at the bearer-only content endpoint. A 401 degrades to no brand
     * (never a sign-out redirect): the caller falls back to the default.
     */
    fetchBrandAssetBytes: (url: string, options?: RequestOptions): Promise<Blob> => {
      return send(url, {
        signal: options?.signal,
        headers: {
          ...readerHeaders(),
        },
      }).then(async (res) => {
        if (!res.ok) throw new ApiError(res.status, `Request failed: ${res.status}`);
        return res.blob();
      });
    },

    /** The caller's light / dark / system preference (issue 109). */
    getThemeMode: (): Promise<{ mode: ThemeMode }> =>
      request<{ mode: ThemeMode }>("/api/v1/meta/theme/mode"),

    /** Persist the caller's light / dark / system preference (issue 109). */
    putThemeMode: (mode: ThemeMode): Promise<{ mode: ThemeMode }> =>
      request<{ mode: ThemeMode }>("/api/v1/meta/theme/mode", {
        method: "PUT",
        body: JSON.stringify({ mode }),
      }),

    /**
     * The tenant's customization rows in entity scope (#41): view patches,
     * property overrides and custom fields, with orphan flags and reasons.
     */
    listCustomizations: (entity: string, kind?: string): Promise<CustomizationItem[]> => {
      const query = kind !== undefined ? `?kind=${encodeURIComponent(kind)}` : "";
      return request<CustomizationItem[]>(`/api/v1/meta/${entity}/customizations${query}`);
    },

    /** Save the tenant's patch for one view; one row per view (#41). */
    createViewPatch: (entity: string, payload: ViewPatchCreate): Promise<ViewPatch> =>
      request<ViewPatch>(`/api/v1/meta/${entity}/view-patches`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Replace the tenant's patch for one view (#41). */
    updateViewPatch: (entity: string, view: string, payload: ViewPatchUpdate): Promise<ViewPatch> =>
      request<ViewPatch>(`/api/v1/meta/${entity}/view-patches/${view}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),

    /** Reset a view to default (delete the tenant's patches for it, #41). */
    deleteViewPatch: (entity: string, view: string): Promise<void> =>
      request<undefined>(`/api/v1/meta/${entity}/view-patches/${view}`, {
        method: "DELETE",
      }),

    /** Override one property of a module-defined field (#41). */
    createPropertyOverride: (
      entity: string,
      payload: PropertyOverrideCreate,
    ): Promise<PropertyOverride> =>
      request<PropertyOverride>(`/api/v1/meta/${entity}/property-overrides`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Change an existing property override (#41). */
    updatePropertyOverride: (
      entity: string,
      field: string,
      property: string,
      value: unknown,
    ): Promise<PropertyOverride> =>
      request<PropertyOverride>(`/api/v1/meta/${entity}/property-overrides/${field}/${property}`, {
        method: "PATCH",
        body: JSON.stringify({ value }),
      }),

    /** Remove a property override (the module default applies again, #41). */
    deletePropertyOverride: (entity: string, field: string, property: string): Promise<void> =>
      request<undefined>(`/api/v1/meta/${entity}/property-overrides/${field}/${property}`, {
        method: "DELETE",
      }),

    /** Dry-run a patch or override without persisting it (#41). */
    previewCustomization: (
      entity: string,
      payload: Record<string, unknown>,
    ): Promise<CustomizationPreview> =>
      request<CustomizationPreview>(`/api/v1/meta/${entity}/customizations/preview`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Orphaned customizations whose target a module upgrade removed (#41). */
    listOrphans: (entity: string): Promise<CustomizationItem[]> =>
      request<CustomizationItem[]>(`/api/v1/meta/${entity}/orphans`),

    /** Discard one customization row (orphaned or live, #41). */
    discardCustomization: (entity: string, id: string): Promise<void> =>
      request<undefined>(`/api/v1/meta/${entity}/customizations/${id}`, {
        method: "DELETE",
      }),

    /** Re-point an orphaned customization at a live target (#41). */
    repointCustomization: (
      entity: string,
      id: string,
      payload: { target?: string; field?: string },
    ): Promise<CustomizationItem> =>
      request<CustomizationItem>(`/api/v1/meta/${entity}/customizations/${id}/repoint`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    getMeta: async (
      entity: string,
      options?: { etag?: string | null; signal?: AbortSignal },
    ): Promise<EtagResult<EntityMeta>> => {
      const res = await send(`/api/v1/meta/${entity}`, {
        signal: options?.signal,
        headers: {
          ...readerHeaders(),
          ...(options?.etag !== undefined && options.etag !== null
            ? { "if-none-match": options.etag }
            : {}),
        },
      });
      if (res.status === 304) {
        return { data: null as never, etag: options?.etag ?? null, notModified: true };
      }
      if (res.status === 401) {
        opts.onUnauthorized?.();
        throw new ApiError(401, "Session expired — please sign in again");
      }
      if (res.status === 404) throw new ApiError(404, "Not found (may be another tenant's record)");
      if (res.status === 403) {
        const body = await readAnswer(res);
        throw new ApiError(403, errorMessage(body, "Request failed: 403"));
      }
      if (!res.ok) {
        const body = await readAnswer(res);
        throw new ApiError(res.status, errorMessage(body, `Request failed: ${res.status}`));
      }
      const etag = res.headers.get("etag");
      return { data: (await res.json()) as EntityMeta, etag, notModified: false };
    },

    getView: async (
      entity: string,
      viewType: string,
      options?: { etag?: string | null; signal?: AbortSignal },
    ): Promise<EtagResult<CompiledView>> => {
      const res = await send(`/api/v1/meta/${entity}/views/${viewType}`, {
        signal: options?.signal,
        headers: {
          ...readerHeaders(),
          ...(options?.etag !== undefined && options.etag !== null
            ? { "if-none-match": options.etag }
            : {}),
        },
      });
      if (res.status === 304) {
        return { data: null as never, etag: options?.etag ?? null, notModified: true };
      }
      if (res.status === 401) {
        opts.onUnauthorized?.();
        throw new ApiError(401, "Session expired — please sign in again");
      }
      if (res.status === 404) throw new ApiError(404, "Not found (may be another tenant's record)");
      if (res.status === 403) {
        const body = await readAnswer(res);
        throw new ApiError(403, errorMessage(body, "Request failed: 403"));
      }
      if (!res.ok) {
        const body = await readAnswer(res);
        throw new ApiError(res.status, errorMessage(body, `Request failed: ${res.status}`));
      }
      const etag = res.headers.get("etag");
      return { data: (await res.json()) as CompiledView, etag, notModified: false };
    },

    listDocuments: (entity: string, params?: ListParams): Promise<ListResponse> =>
      request<ListResponse>(`/api/v1/resource/${entity}${searchParams(params ?? {})}`, {
        signal: params?.signal,
      }),

    /**
     * Grouped aggregation for dashboard charts (`ARCHITECTURE.md` §12,
     * #178): groups rows by a readable select/check/link/date field and
     * reduces one numeric field per group. Server caps value-ordered groups
     * at 50 and folds the tail into a marked `__other__` group
     * (`"other": true`); date buckets stay chronological, keep the most
     * recent `limit` buckets and never fold. Unknown or unreadable fields
     * 400 and missing read grants 403/404 like the list endpoint.
     */
    aggregateDocuments: (entity: string, params: AggregateParams): Promise<AggregateResponse> => {
      const query = new URLSearchParams();
      query.set("group_by", params.group_by);
      if (params.measure !== undefined) query.set("measure", params.measure);
      if (params.field !== undefined) query.set("field", params.field);
      if (params.bucket !== undefined) query.set("bucket", params.bucket);
      if (params.limit !== undefined) query.set("limit", String(params.limit));
      if (params.filters !== undefined) {
        query.set(
          "filters",
          typeof params.filters === "string" ? params.filters : JSON.stringify(params.filters),
        );
      }
      return request<AggregateResponse>(
        `/api/v1/resource/${entity}/aggregate?${query.toString()}`,
        { signal: params.signal },
      );
    },

    /**
     * Link autocomplete (`ARCHITECTURE.md` §12): returns only `id`, `name`
     * and the entity's readable title/search fields within the caller's
     * tenant, record rules and field permissions. Blank queries return no
     * rows; stale requests should pass an `AbortSignal` (the link widgets
     * abort the previous keystroke's request). Unknown entities 404, which
     * surfaces as `ApiError` like any other missing document.
     */
    searchLinks: (
      entity: string,
      query: string,
      options?: { limit?: number; signal?: AbortSignal },
    ): Promise<LinkSearchResult> => {
      const params = new URLSearchParams();
      params.set("q", query);
      if (options?.limit !== undefined) params.set("limit", String(options.limit));
      return request<LinkSearchResult>(`/api/v1/resource/${entity}/search?${params.toString()}`, {
        signal: options?.signal,
      });
    },

    getDocument: <T = Document>(entity: string, id: string, options?: RequestOptions): Promise<T> =>
      request<T>(`/api/v1/resource/${entity}/${id}`, { signal: options?.signal }),

    /** What the caller may do with this record: roles, shares and record rules together. */
    getDocumentRights: (
      entity: string,
      id: string,
      options?: RequestOptions,
    ): Promise<DocumentRights> =>
      request<DocumentRights>(`/api/v1/resource/${entity}/${id}/rights`, {
        signal: options?.signal,
      }),

    /**
     * Read the tenant's singleton settings document, creating it from
     * field defaults on first read (`ARCHITECTURE.md` §20, issue #180).
     * `read` grant required; the document carries `id` and `version` like
     * any resource row, so the form's conflict flow is unchanged.
     */
    getSettings: (entity: string, options?: RequestOptions): Promise<Document> =>
      request<Document>(`/api/v1/settings/${entity}`, { signal: options?.signal }),

    /**
     * Patch the tenant's singleton settings document; the body carries the
     * current `version`. Stale versions 409 exactly like the resource
     * endpoint, so the form's conflict banner is unchanged.
     */
    patchSettings: (
      entity: string,
      values: Record<string, unknown> & { version: number },
      options?: WriteOptions,
    ): Promise<Document> =>
      request<Document>(`/api/v1/settings/${entity}`, {
        method: "PATCH",
        body: JSON.stringify(values),
        headers: keyHeader(options),
      }),

    /** With an `idempotencyKey` a repeated create answers with the first one's record. */
    createDocument: <T = Document>(
      entity: string,
      values: Record<string, unknown>,
      options?: WriteOptions,
    ): Promise<T> =>
      request<T>(`/api/v1/resource/${entity}`, {
        method: "POST",
        body: JSON.stringify(values),
        headers: keyHeader(options),
      }),

    /** With an `idempotencyKey` a repeated change answers with what the first one made. */
    updateDocument: <T = Document>(
      entity: string,
      id: string,
      values: Record<string, unknown> & { version: number },
      options?: WriteOptions,
    ): Promise<T> =>
      request<T>(`/api/v1/resource/${entity}/${id}`, {
        method: "PATCH",
        body: JSON.stringify(values),
        headers: keyHeader(options),
      }),

    /**
     * Run a lifecycle or workflow action (`POST .../actions/{action}`,
     * issues #23 and #44). Carries the optimistic-lock `version` and,
     * for transitions with `require_comment`, a `comment`. The optional
     * `idempotencyKey` goes out as `Idempotency-Key` so a network retry
     * replays instead of double-submitting (issue #272); callers keep
     * the same key across retries of one user-confirmed action.
     */
    runTransition: <T = Document>(
      entity: string,
      id: string,
      action: string,
      payload: { version: number; comment?: string },
      options?: WriteOptions,
    ): Promise<T> => {
      const encodedAction = encodeURIComponent(action);
      return request<T>(`/api/v1/resource/${entity}/${id}/actions/${encodedAction}`, {
        method: "POST",
        body: JSON.stringify(payload),
        headers: keyHeader(options),
      });
    },

    /** Read the effective workflow for one entity (issue #44). */
    getWorkflow: (entity: string): Promise<WorkflowResponse> =>
      request<WorkflowResponse>(`/api/v1/meta/${entity}/workflow`),

    /** Replace the tenant's workflow for one entity (Tenant Admin, #44). */
    putWorkflow: (
      entity: string,
      payload: Pick<WorkflowDefinition, "states" | "transitions"> & {
        workflow?: string;
      },
    ): Promise<WorkflowResponse> =>
      request<WorkflowResponse>(`/api/v1/meta/${entity}/workflow`, {
        method: "PUT",
        body: JSON.stringify(payload),
      }),

    /** Reset the workflow to the module default (Tenant Admin, #44). */
    deleteWorkflow: (entity: string): Promise<void> =>
      request<undefined>(`/api/v1/meta/${entity}/workflow`, {
        method: "DELETE",
      }),

    /**
     * Document history, newest first (`ARCHITECTURE.md` §19, issue 168).
     * Keyset-paginated: pass `next_cursor` back as `cursor`. Actor ids
     * resolve to display names via `actor.label` when known (`"Someone"`
     * is the UI fallback, never a raw UUID).
     */
    getTimeline: (
      entity: string,
      id: string,
      params?: { limit?: number; cursor?: string; signal?: AbortSignal },
    ): Promise<TimelineResponse> => {
      const query = new URLSearchParams();
      if (params?.limit !== undefined) query.set("limit", String(params.limit));
      if (params?.cursor !== undefined) query.set("cursor", params.cursor);
      const suffix = query.toString();
      return request<TimelineResponse>(
        `/api/v1/resource/${entity}/${id}/timeline${suffix.length > 0 ? `?${suffix}` : ""}`,
        { signal: params?.signal },
      );
    },

    /** A document's comments, newest first (§20). */
    listComments: (
      entity: string,
      id: string,
      params?: { limit?: number; cursor?: string; signal?: AbortSignal },
    ): Promise<CommentListResponse> => {
      const query = new URLSearchParams();
      if (params?.limit !== undefined) query.set("limit", String(params.limit));
      if (params?.cursor !== undefined) query.set("cursor", params.cursor);
      const suffix = query.toString();
      return request<CommentListResponse>(
        `/api/v1/resource/${entity}/${id}/comments${suffix.length > 0 ? `?${suffix}` : ""}`,
        { signal: params?.signal },
      );
    },

    /** Comment on a document; `mentions` holds mentioned user ids (§20). */
    createComment: (
      entity: string,
      id: string,
      payload: { body: string; mentions?: string[] },
      options?: WriteOptions,
    ): Promise<CommentItem> =>
      request<CommentItem>(`/api/v1/resource/${entity}/${id}/comments`, {
        method: "POST",
        body: JSON.stringify(payload),
        headers: keyHeader(options),
      }),

    /** Edit a comment; only the author may edit (§20). */
    patchComment: (
      entity: string,
      id: string,
      commentId: string,
      payload: { body: string },
    ): Promise<CommentItem> =>
      request<CommentItem>(`/api/v1/resource/${entity}/${id}/comments/${commentId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),

    /** Soft-delete a comment; the author or a Tenant Admin may delete. */
    deleteComment: (entity: string, id: string, commentId: string): Promise<void> =>
      request<undefined>(`/api/v1/resource/${entity}/${id}/comments/${commentId}`, {
        method: "DELETE",
      }),

    /**
     * Document attachments (`ARCHITECTURE.md` §20). Uploads go straight
     * to storage: `requestAttachmentUpload` returns a `pending` id plus a
     * presigned PUT, the browser PUTs the bytes, then `finalize` verifies
     * size/checksum (and image magic bytes) and marks the row `attached`.
     * Pass `documentId: null` for a document being created; the write
     * claims the ids. Permission model: upload needs write on the parent
     * (or create for a new document), list/download need read, delete
     * needs write — another tenant's id reads as 404.
     */
    requestAttachmentUpload: (
      entity: string,
      documentId: string | null,
      payload: { filename: string; size: number; content_type: string; field_name?: string },
    ): Promise<RequestUploadResponse> => {
      const path =
        documentId === null
          ? `/api/v1/resource/${entity}/attachments/uploads`
          : `/api/v1/resource/${entity}/${documentId}/attachments/uploads`;
      return request<RequestUploadResponse>(path, {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },

    /** Verify the stored object and mark the upload `attached`. */
    finalizeAttachmentUpload: (
      entity: string,
      attachmentId: string,
      payload: { checksum_sha256?: string },
    ): Promise<AttachmentItem> =>
      request<AttachmentItem>(`/api/v1/resource/${entity}/attachments/${attachmentId}/finalize`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** A document's attached files, newest first, with fresh download URLs. */
    listAttachments: (
      entity: string,
      documentId: string,
      params?: { limit?: number; field_name?: string; signal?: AbortSignal },
    ): Promise<AttachmentListResponse> => {
      const query = new URLSearchParams();
      if (params?.limit !== undefined) query.set("limit", String(params.limit));
      if (params?.field_name !== undefined) query.set("field_name", params.field_name);
      const suffix = query.toString();
      return request<AttachmentListResponse>(
        `/api/v1/resource/${entity}/${documentId}/attachments${suffix.length > 0 ? `?${suffix}` : ""}`,
        { signal: params?.signal },
      );
    },

    /** One attached file with a fresh download URL (read on the parent). */
    getAttachment: (
      entity: string,
      attachmentId: string,
      options?: RequestOptions,
    ): Promise<AttachmentItem> =>
      request<AttachmentItem>(`/api/v1/resource/${entity}/attachments/${attachmentId}`, {
        signal: options?.signal,
      }),

    /** Soft-delete one file (write on the parent); the cleanup job purges it. */
    deleteAttachment: (entity: string, attachmentId: string): Promise<void> =>
      request<undefined>(`/api/v1/resource/${entity}/attachments/${attachmentId}`, {
        method: "DELETE",
      }),
    /**
     * Tenant members who may read the document, for @mentions (§20).
     * At most `limit` (default 20, max 20) `{ id, label }` rows, keyed
     * off the current tenant — other tenants' members never appear.
     */
    listMentionable: (
      entity: string,
      id: string,
      params?: { q?: string; limit?: number; signal?: AbortSignal },
    ): Promise<{ items: MentionableItem[] }> => {
      const query = new URLSearchParams();
      if (params?.q !== undefined) query.set("q", params.q);
      if (params?.limit !== undefined) query.set("limit", String(params.limit));
      const suffix = query.toString();
      return request<{ items: MentionableItem[] }>(
        `/api/v1/resource/${entity}/${id}/mentionable${suffix.length > 0 ? `?${suffix}` : ""}`,
        { signal: params?.signal },
      );
    },

    /**
     * Apps catalog rows with per-tenant state (`ARCHITECTURE.md` §9.7,
     * issue #84). Readable by any tenant member; the backend stays the
     * authority for tenant scoping.
     */
    listModules: (options?: RequestOptions): Promise<ModuleSummary[]> =>
      request<ModuleSummary[]>("/api/v1/modules", { signal: options?.signal }),

    /** One module's manifest metadata plus per-tenant state. */
    getModule: (name: string, options?: RequestOptions): Promise<ModuleDetail> =>
      request<ModuleDetail>(`/api/v1/modules/${name}`, { signal: options?.signal }),

    /**
     * Preview enabling a module: resolves `to_enable` (the module plus
     * its disabled dependencies) and `already_enabled` without applying
     * anything (`applied` is false). Needs the Tenant Admin role — a 403
     * surfaces as `ApiError` for the UI to explain.
     */
    previewEnable: (name: string): Promise<EnableResult> =>
      request<EnableResult>(`/api/v1/modules/${name}/enable`, {
        method: "POST",
        body: JSON.stringify({ preview: true }),
      }),

    /** Enable a module and its disabled dependencies. */
    enableModule: (name: string): Promise<EnableResult> =>
      request<EnableResult>(`/api/v1/modules/${name}/enable`, {
        method: "POST",
        body: JSON.stringify({}),
      }),

    /**
     * Preview disabling a module: resolves the `to_disable` cascade
     * (the target plus enabled dependents) without applying anything.
     * Disabling with enabled dependents needs an explicit confirmation,
     * applied via `force` on `disableModule`.
     */
    previewDisable: (name: string): Promise<DisableResult> =>
      request<DisableResult>(`/api/v1/modules/${name}/disable`, {
        method: "POST",
        body: JSON.stringify({ preview: true }),
      }),

    /**
     * Disable a module. Pass `force: true` only after the user confirmed
     * the previewed cascade over enabled dependents.
     */
    disableModule: (name: string, options?: { force?: boolean }): Promise<DisableResult> =>
      request<DisableResult>(`/api/v1/modules/${name}/disable`, {
        method: "POST",
        body: JSON.stringify({ force: options?.force ?? false }),
      }),

    /**
     * Platform-only module operations (`ARCHITECTURE.md` §9.7, issue
     * #84): database-level install/upgrade/uninstall run as background
     * jobs. Every route needs the `platform_admin` JWT claim — a tenant
     * admin call fails with 403, which surfaces as `ApiError` for the UI
     * to explain. `?preview=true` plans (200, `applied` false) run
     * nothing; the launch call answers 202 with the fresh `PlatformJob`.
     * Poll `getPlatformJob` until the job reaches a terminal state
     * (`succeeded` / `failed`).
     */
    previewInstall: (name: string): Promise<ModulePlan> =>
      request<ModulePlan>(`/api/v1/platform/modules/${name}/install?preview=true`, {
        method: "POST",
        body: JSON.stringify({}),
      }),

    /** Install a module at database level as a background job (202). */
    installModule: (name: string): Promise<PlatformJob> =>
      request<PlatformJob>(`/api/v1/platform/modules/${name}/install`, {
        method: "POST",
        body: JSON.stringify({}),
      }),

    /** Preview a database-level upgrade (plan only, runs nothing). */
    previewUpgrade: (name: string): Promise<ModulePlan> =>
      request<ModulePlan>(`/api/v1/platform/modules/${name}/upgrade?preview=true`, {
        method: "POST",
        body: JSON.stringify({}),
      }),

    /** Upgrade a module at database level as a background job (202). */
    upgradeModule: (name: string): Promise<PlatformJob> =>
      request<PlatformJob>(`/api/v1/platform/modules/${name}/upgrade`, {
        method: "POST",
        body: JSON.stringify({}),
      }),

    /**
     * Preview a database-level uninstall: installed dependents plus
     * the tenants that have the module enabled (runs nothing).
     */
    previewUninstall: (name: string): Promise<UninstallPreview> =>
      request<UninstallPreview>(`/api/v1/platform/modules/${name}/uninstall?preview=true`, {
        method: "POST",
        body: JSON.stringify({}),
      }),

    /**
     * Uninstall a module at database level as a background job (202).
     * `confirm` must name the module explicitly; uninstalling while
     * installed dependents remain fails with 409. Data is kept — the
     * module is disabled for every tenant and marked `to_remove`.
     */
    uninstallModule: (name: string): Promise<PlatformJob> =>
      request<PlatformJob>(`/api/v1/platform/modules/${name}/uninstall`, {
        method: "POST",
        body: JSON.stringify({ confirm: name }),
      }),

    /** One platform job: state, progress, safe log, failure reason. */
    getPlatformJob: (jobId: string, options?: RequestOptions): Promise<PlatformJob> =>
      request<PlatformJob>(`/api/v1/platform/jobs/${jobId}`, { signal: options?.signal }),

    /**
     * Member directory (issue 215, Tenant Admins only): id, email,
     * display name, roles and profiles, last sign-in, active flag.
     */
    listUsers: (options?: UserListOptions): Promise<UserList> =>
      request<UserList>(`/api/v1/users${userListQuery(options)}`, {
        signal: options?.signal,
      }),

    /** Assignable roles and profiles for the invite dialog and editor. */
    listAssignables: (options?: RequestOptions): Promise<UserAssignables> =>
      request<UserAssignables>("/api/v1/users/assignables", { signal: options?.signal }),

    /** One member of the caller's tenant (404 for foreign users). */
    getUser: (userId: string, options?: RequestOptions): Promise<TenantUser> =>
      request<TenantUser>(`/api/v1/users/${userId}`, { signal: options?.signal }),

    /** Edit a member's name, type, roles and profiles. */
    updateUser: (userId: string, patch: UpdateUserInput): Promise<TenantUser> =>
      request<TenantUser>(`/api/v1/users/${userId}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      }),

    /** Remove a membership (history is kept, sessions revoked). */
    removeUser: (userId: string): Promise<void> =>
      request<undefined>(`/api/v1/users/${userId}`, { method: "DELETE" }),

    /** Deactivate with immediate effect (reversible). */
    deactivateUser: (userId: string): Promise<TenantUser> =>
      request<TenantUser>(`/api/v1/users/${userId}/deactivate`, { method: "POST" }),

    /** Reactivate a deactivated membership. */
    reactivateUser: (userId: string): Promise<TenantUser> =>
      request<TenantUser>(`/api/v1/users/${userId}/reactivate`, { method: "POST" }),

    /** A member's sessions plus last sign-in (global sign-out only). */
    listUserSessions: (userId: string, options?: RequestOptions): Promise<UserSessions> =>
      request<UserSessions>(`/api/v1/users/${userId}/sessions`, {
        signal: options?.signal,
      }),

    /** Sign a member out everywhere (sessions + refresh tokens). */
    signOutUser: (userId: string): Promise<{ revoked: number }> =>
      request<{ revoked: number }>(`/api/v1/users/${userId}/sign-out`, {
        method: "POST",
      }),

    /** Trigger the password-recovery email for a member. */
    forcePasswordReset: (userId: string): Promise<void> =>
      request<undefined>(`/api/v1/users/${userId}/force-password-reset`, {
        method: "POST",
      }),

    /** Invite a colleague by email (capped per tenant per hour). */
    inviteUser: (input: InviteUserInput): Promise<Invitation> =>
      request<Invitation>("/api/v1/users/invite", {
        method: "POST",
        body: JSON.stringify(input),
      }),

    /** The tenant's invitations (never tokens: none is stored). */
    listInvitations: (options?: InvitationListOptions): Promise<InvitationList> =>
      request<InvitationList>(
        options?.status !== undefined
          ? `/api/v1/invitations?status=${options.status}`
          : "/api/v1/invitations",
        { signal: options?.signal },
      ),

    /** Resend a pending invitation's email. */
    resendInvitation: (invitationId: string): Promise<Invitation> =>
      request<Invitation>(`/api/v1/invitations/${invitationId}/resend`, {
        method: "POST",
      }),

    /** Revoke a pending invitation (it can never be accepted). */
    revokeInvitation: (invitationId: string): Promise<Invitation> =>
      request<Invitation>(`/api/v1/invitations/${invitationId}/revoke`, {
        method: "POST",
      }),

    /**
     * The caller's own pending invitations by verified email, whatever
     * tenant they currently belong to (powers `/accept-invitation`).
     */
    listMyInvitations: (options?: RequestOptions): Promise<PendingInvitation[]> =>
      request<PendingInvitation[]>("/api/v1/invitations/pending", {
        signal: options?.signal,
      }),

    /**
     * Accept an invitation: join its tenant with the invited roles. The
     * caller then refreshes the auth session so the next token
     * carries the new tenant.
     */
    acceptInvitation: (invitationId: string): Promise<{ tenant_id: string }> =>
      request<{ tenant_id: string }>("/api/v1/invitations/accept", {
        method: "POST",
        body: JSON.stringify({ invitation_id: invitationId }),
      }),

    /** The caller's own profile and per-user settings. */
    getProfile: (options?: RequestOptions): Promise<UserProfile> =>
      request<UserProfile>("/api/v1/profile", { signal: options?.signal }),

    /** Edit the caller's own display name, language and time zone. */
    updateProfile: (patch: UpdateProfileInput): Promise<UserProfile> =>
      request<UserProfile>("/api/v1/profile", {
        method: "PATCH",
        body: JSON.stringify(patch),
      }),

    /**
     * Kernel language registry with the tenant's default language, the
     * allowed-language restriction, and the resolved language for the
     * caller (user, tenant default, Accept-Language, then English).
     */
    getLanguages: (options?: RequestOptions): Promise<LanguageList> =>
      request<LanguageList>("/api/v1/meta/languages", { signal: options?.signal }),

    /**
     * Tenant string overrides for one language, merged by the shell over
     * the static catalogs so a tenant admin can override any string.
     */
    getStrings: (language?: string, options?: RequestOptions): Promise<TenantStrings> =>
      request<TenantStrings>(
        language !== undefined && language !== ""
          ? `/api/v1/meta/strings?language=${encodeURIComponent(language)}`
          : "/api/v1/meta/strings",
        { signal: options?.signal },
      ),

    /** The tenant's language settings (default + allowed list). */
    getTenantLanguage: (options?: RequestOptions): Promise<TenantLanguageSettings> =>
      request<TenantLanguageSettings>("/api/v1/tenants/current", {
        signal: options?.signal,
      }),

    /** Update the tenant's language settings (tenant admin only). */
    updateTenantLanguage: (patch: UpdateTenantLanguageInput): Promise<TenantLanguageSettings> =>
      request<TenantLanguageSettings>("/api/v1/tenants/current", {
        method: "PATCH",
        body: JSON.stringify(patch),
      }),

    /**
     * Sign the caller out everywhere through the auth sidecar, then the caller
     * signs out locally too. A 401 here means the token is already gone.
     */
    signOutEverywhere: (): Promise<void> =>
      request<undefined>(
        "/api/v1/profile/sign-out-everywhere",
        { method: "POST" },
        { silentUnauthorized: true },
      ),

    /**
     * Tenant members with their roles (issue #92, slice 2): backs every
     * admin user picker. Admin roles only; `q` matches display names.
     */
    listTenantMembers: (params?: {
      q?: string;
      limit?: number;
      signal?: AbortSignal;
    }): Promise<{ items: TenantMember[] }> => {
      const query = new URLSearchParams();
      if (params?.q !== undefined) query.set("q", params.q);
      if (params?.limit !== undefined) query.set("limit", String(params.limit));
      const suffix = query.toString();
      return request<{ items: TenantMember[] }>(
        `/api/v1/access/users${suffix.length > 0 ? `?${suffix}` : ""}`,
        { signal: params?.signal },
      );
    },

    /** Every tenant role with member counts and standard marking. */
    listRoles: (options?: RequestOptions): Promise<AccessRole[]> =>
      request<AccessRole[]>("/api/v1/access/roles", { signal: options?.signal }),

    /** Create one custom tenant role (standard names are reserved). */
    createRole: (payload: {
      name: string;
      description?: string | null;
      desk_access?: boolean;
    }): Promise<AccessRole> =>
      request<AccessRole>("/api/v1/access/roles", {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Rename a role (custom roles only) or edit its blurb/desk access. */
    updateRole: (
      roleId: string,
      payload: { name?: string; description?: string | null; desk_access?: boolean },
    ): Promise<AccessRole> =>
      request<AccessRole>(`/api/v1/access/roles/${roleId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),

    /** Delete a custom role; standards and the last admin stay put. */
    deleteRole: (roleId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/roles/${roleId}`, { method: "DELETE" }),

    /** Every role profile with its roles and assigned-user count. */
    listRoleProfiles: (options?: RequestOptions): Promise<RoleProfile[]> =>
      request<RoleProfile[]>("/api/v1/access/role-profiles", { signal: options?.signal }),

    /** One role profile with its roles and assigned members. */
    getRoleProfile: (profileId: string, options?: RequestOptions): Promise<RoleProfile> =>
      request<RoleProfile>(`/api/v1/access/role-profiles/${profileId}`, {
        signal: options?.signal,
      }),

    /** Create a named bundle of roles (members assigned separately). */
    createRoleProfile: (payload: {
      name: string;
      description?: string | null;
      roles?: string[];
    }): Promise<RoleProfile> =>
      request<RoleProfile>("/api/v1/access/role-profiles", {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Rename a profile or replace its bundle (members re-sync on save). */
    updateRoleProfile: (
      profileId: string,
      payload: { name?: string; description?: string | null; roles?: string[] },
    ): Promise<RoleProfile> =>
      request<RoleProfile>(`/api/v1/access/role-profiles/${profileId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),

    /** Delete a profile; synced grants go, direct grants stay. */
    deleteRoleProfile: (profileId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/role-profiles/${profileId}`, { method: "DELETE" }),

    /** Assign one member; the sync trigger grants the bundle's roles. */
    assignRoleProfile: (profileId: string, userId: string): Promise<{ profile_id: string }> =>
      request<{ profile_id: string }>(`/api/v1/access/role-profiles/${profileId}/members`, {
        method: "POST",
        body: JSON.stringify({ user_id: userId }),
      }),

    /** Unassign one member; profile-derived roles go, direct grants stay. */
    unassignRoleProfile: (profileId: string, userId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/role-profiles/${profileId}/members/${userId}`, {
        method: "DELETE",
      }),

    /** Every module profile with blocked modules and member counts. */
    listModuleProfiles: (options?: RequestOptions): Promise<ModuleProfile[]> =>
      request<ModuleProfile[]>("/api/v1/access/module-profiles", {
        signal: options?.signal,
      }),

    /** One module profile with its blocked modules and members. */
    getModuleProfile: (profileId: string, options?: RequestOptions): Promise<ModuleProfile> =>
      request<ModuleProfile>(`/api/v1/access/module-profiles/${profileId}`, {
        signal: options?.signal,
      }),

    /** Create a blocked-modules bundle (members assigned separately). */
    createModuleProfile: (payload: {
      name: string;
      description?: string | null;
      blocked_modules?: string[];
    }): Promise<ModuleProfile> =>
      request<ModuleProfile>("/api/v1/access/module-profiles", {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Rename a profile or replace its blocked list (next request). */
    updateModuleProfile: (
      profileId: string,
      payload: { name?: string; description?: string | null; blocked_modules?: string[] },
    ): Promise<ModuleProfile> =>
      request<ModuleProfile>(`/api/v1/access/module-profiles/${profileId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),

    /** Delete a module profile; blocked modules return on next request. */
    deleteModuleProfile: (profileId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/module-profiles/${profileId}`, { method: "DELETE" }),

    /** Assign one member; their next request enforces the blocked list. */
    assignModuleProfile: (profileId: string, userId: string): Promise<{ profile_id: string }> =>
      request<{ profile_id: string }>(`/api/v1/access/module-profiles/${profileId}/members`, {
        method: "POST",
        body: JSON.stringify({ user_id: userId }),
      }),

    /** Unassign one member from a module profile. */
    unassignModuleProfile: (profileId: string, userId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/module-profiles/${profileId}/members/${userId}`, {
        method: "DELETE",
      }),

    /** A member's User Permissions (or every member's when unfiltered). */
    listUserPermissions: (params?: {
      user_id?: string;
      signal?: AbortSignal;
    }): Promise<UserPermission[]> => {
      const query = new URLSearchParams();
      if (params?.user_id !== undefined) query.set("user_id", params.user_id);
      const suffix = query.toString();
      return request<UserPermission[]>(
        `/api/v1/access/user-permissions${suffix.length > 0 ? `?${suffix}` : ""}`,
        { signal: params?.signal },
      );
    },

    /** Restrict one user to one record; applies on their next request. */
    createUserPermission: (payload: {
      user_id: string;
      entity_key: string;
      value: string;
      apply_to_all?: boolean;
      entities?: string[];
      is_default?: boolean;
    }): Promise<UserPermission> =>
      request<UserPermission>("/api/v1/access/user-permissions", {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Apply one restriction to many users (at most 100 per call). */
    bulkUserPermissions: (payload: {
      user_ids: string[];
      entity_key: string;
      value: string;
      apply_to_all?: boolean;
      entities?: string[];
      is_default?: boolean;
    }): Promise<UserPermissionBulkResult> =>
      request<UserPermissionBulkResult>("/api/v1/access/user-permissions/bulk", {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Every service account that is not deleted. */
    listServiceAccounts: async (options?: RequestOptions): Promise<ServiceAccount[]> =>
      (
        await request<{ items: ServiceAccount[] }>("/api/v1/access/service-accounts", {
          signal: options?.signal,
        })
      ).items,

    /** The record types a scope can name, with the actions the caller holds. */
    listServiceAccountRecordTypes: async (
      options?: RequestOptions,
    ): Promise<ServiceAccountRecordType[]> =>
      (
        await request<{ items: ServiceAccountRecordType[] }>(
          "/api/v1/access/service-accounts/record-types",
          { signal: options?.signal },
        )
      ).items,

    /** Create a service account; it can't sign in before it has a secret. */
    createServiceAccount: (payload: ServiceAccountInput): Promise<ServiceAccount> =>
      request<ServiceAccount>("/api/v1/access/service-accounts", {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Change a service account at the version that was read. */
    updateServiceAccount: (
      accountId: string,
      payload: { version: number; enabled?: boolean } & Partial<ServiceAccountInput>,
    ): Promise<ServiceAccount> =>
      request<ServiceAccount>(`/api/v1/access/service-accounts/${accountId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),

    /** Delete a service account and its secrets for good. */
    deleteServiceAccount: (accountId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/service-accounts/${accountId}`, { method: "DELETE" }),

    /** Issue a secret; the one before it ends after `overlap_hours`. */
    issueServiceAccountSecret: (
      accountId: string,
      payload: { overlap_hours: number },
    ): Promise<IssuedServiceAccountSecret> =>
      request<IssuedServiceAccountSecret>(`/api/v1/access/service-accounts/${accountId}/secrets`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** End a secret and every token made with it, at once. */
    revokeServiceAccountSecret: (accountId: string, secretId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/service-accounts/${accountId}/secrets/${secretId}`, {
        method: "DELETE",
      }),

    /** Lift one restriction; the member's next request sees every record. */
    deleteUserPermission: (permissionId: string): Promise<void> =>
      request<undefined>(`/api/v1/access/user-permissions/${permissionId}`, {
        method: "DELETE",
      }),

    /**
     * One entity's rights matrix: module default beside tenant override
     * per role x level x owner cell, with the effective grant the engine
     * enforces. Backs the Role Permission Manager.
     */
    getRightsMatrix: (entity: string, options?: RequestOptions): Promise<RightsMatrix> => {
      const query = new URLSearchParams({ entity });
      return request<RightsMatrix>(`/api/v1/access/matrix?${query.toString()}`, {
        signal: options?.signal,
      });
    },

    /**
     * Save one matrix cell as a tenant `permission_rule` (tighten-only).
     * Rights the module never granted are a 400 naming each right;
     * saving exactly the module grant deletes the override (`reset`).
     */
    saveMatrixCell: (payload: {
      entity: string;
      role: string;
      permlevel: number;
      if_owner: boolean;
      rights: Record<string, boolean>;
    }): Promise<{ reset: boolean; entity: string }> =>
      request<{ reset: boolean; entity: string }>("/api/v1/access/matrix/cells", {
        method: "PUT",
        body: JSON.stringify(payload),
      }),

    /** Reset one cell to the module default (delete the override row). */
    resetMatrixCell: (params: {
      entity: string;
      role: string;
      permlevel: number;
      if_owner: boolean;
    }): Promise<{ reset: boolean; entity: string }> => {
      const query = new URLSearchParams({
        entity: params.entity,
        role: params.role,
        permlevel: String(params.permlevel),
        if_owner: String(params.if_owner),
      });
      return request<{ reset: boolean; entity: string }>(
        `/api/v1/access/matrix/cells?${query.toString()}`,
        { method: "DELETE" },
      );
    },

    /**
     * Explain whether a tenant member may perform an action, and why
     * (issue #92, slice 1): one entry per enforcement layer with the
     * deciding one. Admin roles only, own tenant only.
     */
    inspectPermission: (params: {
      user_id: string;
      entity_key: string;
      right: string;
      document_id?: string;
      signal?: AbortSignal;
    }): Promise<InspectorResult> => {
      const query = new URLSearchParams({
        user_id: params.user_id,
        entity_key: params.entity_key,
        right: params.right,
      });
      if (params.document_id !== undefined) query.set("document_id", params.document_id);
      return request<InspectorResult>(`/api/v1/permissions/inspect?${query.toString()}`, {
        signal: params.signal,
      });
    },

    /** One document's shares; needs the `share` right on its entity. */
    listShares: (
      entity: string,
      documentId: string,
      options?: RequestOptions,
    ): Promise<DocShare[]> => {
      const query = new URLSearchParams({ entity_key: entity, document_id: documentId });
      return request<DocShare[]>(`/api/v1/shares?${query.toString()}`, {
        signal: options?.signal,
      });
    },

    /** Share one document (or the whole tenant when `userId` is null). */
    createShare: (payload: {
      entity_key: string;
      document_id: string;
      shared_with_user_id?: string | null;
      can_write?: boolean;
      can_submit?: boolean;
      can_share?: boolean;
    }): Promise<DocShare> =>
      request<DocShare>("/api/v1/shares", {
        method: "POST",
        body: JSON.stringify(payload),
      }),

    /** Revoke one share; needs the `share` right on its entity. */
    deleteShare: (shareId: string): Promise<void> =>
      request<undefined>(`/api/v1/shares/${shareId}`, { method: "DELETE" }),
  };
}

export type ApiClient = ReturnType<typeof createApiClient>;
