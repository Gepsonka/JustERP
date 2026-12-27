import { zodResolver } from "@hookform/resolvers/zod";
import {
  activityKeys,
  ApiError,
  availableTransitions,
  buildZodSchema,
  cancelsByTransition,
  canEditInState,
  editRolesOfState,
  fieldLabel,
  lockedFieldsForState,
  newIdempotencyKey,
  resourceKeys,
  settingsKeys,
  useI18n,
  useSessionStore,
  useUiStore,
  forgetUnsavedChanges,
  type Document,
  type EntityMeta,
  type FieldDef,
  type FieldValidationError,
  type I18nContextValue,
  type WorkflowTransition,
} from "@justerp/engine";
import { clearLinkLabelCache, type PendingLinks } from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type SyntheticEvent,
} from "react";
import { useForm } from "react-hook-form";
import { useNavigate } from "react-router-dom";
import { getApi } from "../app/api.js";

/** Lifecycle states (§11): 0 Draft, 1 Submitted, 2 Cancelled. */
export type DocLifecycleStatus = 0 | 1 | 2;

/** Read the engine-managed `docstatus` (null for new/unknown documents). */
export function docStatusOf(doc: Document | undefined): DocLifecycleStatus | null {
  const raw: unknown = doc?.docstatus;
  return raw === 0 || raw === 1 || raw === 2 ? raw : null;
}

/** Form values from a saved document (missing fields become `null`). */
export function documentValues(meta: EntityMeta, doc: Document): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const field of meta.fields) {
    // Read-only fields still render (totals, a server-computed tax
    // breakdown): they belong in the form state, while submitPayload keeps
    // them out of the wire body. Computed fields have no storage, but the
    // form knows them: without the key it would count as changed forever
    // after the first edit, also one that was taken back.
    if (field.type === "computed") {
      values[field.name] = undefined;
      continue;
    }
    const value: unknown = doc[field.name];
    values[field.name] = value === undefined ? (field.default ?? null) : value;
  }
  return values;
}

function isEditableField(field: FieldDef): boolean {
  return field.read_only !== true && field.type !== "computed";
}

/** Whether a person sees nothing in the field; `[]` and `""` are JSON of their own. */
function isEmpty(field: FieldDef, value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (field.type === "json" || field.type === "table") return false;
  return value === "" || (Array.isArray(value) && value.length === 0);
}

/**
 * What a save sends: only editable fields travel over the wire, unknown keys
 * never do. `before` is what the form started from: the saved document, or
 * the defaults of a new one.
 *
 * `null` empties a field, so it goes out only for one that had a value in
 * `before` and has none now. A field that was empty all along is left out: a
 * new document then gets what the server fills in, and an update stays silent
 * about it.
 *
 * Attachment widgets hold stored references (`AttachmentRef`), but the API
 * speaks id lists: `attachment` fields submit `string[]`, `image` fields one
 * id. Table rows keep their engine keys but lose their read-only columns,
 * such as the computed amount of an invoice line, which the API refuses.
 */
export function submitPayload(
  meta: EntityMeta,
  values: Record<string, unknown>,
  before: Record<string, unknown>,
): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const field of meta.fields) {
    if (!isEditableField(field)) continue;
    const value = wireValue(field, values[field.name]);
    if (!isEmpty(field, value)) payload[field.name] = value;
    else if (!isEmpty(field, before[field.name])) payload[field.name] = null;
  }
  return payload;
}

function wireValue(field: FieldDef, value: unknown): unknown {
  if (value === null || value === undefined) return value;
  if (field.type === "attachment") return storedIds(value);
  if (field.type === "image") return storedIds(value)[0];
  if (field.type === "table") return editableRows(field, value);
  return value;
}

/** The rows of a table field without its read-only columns. */
function editableRows(field: FieldDef, value: unknown): unknown {
  const locked = new Set(
    (field.options?.fields ?? [])
      .filter((column) => !isEditableField(column))
      .map((column) => column.name),
  );
  if (!Array.isArray(value) || locked.size === 0) return value;
  return value.map((row: unknown) =>
    typeof row === "object" && row !== null
      ? Object.fromEntries(Object.entries(row).filter(([name]) => !locked.has(name)))
      : row,
  );
}

/** Stored ids inside a widget value: raw id strings plus references. */
function storedIds(value: unknown): string[] {
  const list = Array.isArray(value) ? value : [value];
  const ids: string[] = [];
  for (const item of list) {
    if (typeof item === "string" && item !== "") ids.push(item);
    else if (typeof item === "object" && item !== null) {
      const id: unknown = (item as { id?: unknown }).id;
      if (typeof id === "string" && id !== "") ids.push(id);
    }
  }
  return ids;
}

type SetServerError = (field: string, error: { type: "server"; message: string }) => void;

/** What a server field name points to: a field, a row of a table, or a cell of it. */
interface ServerPlace {
  field: FieldDef;
  row?: number;
  column?: FieldDef;
}

function serverPlace(meta: EntityMeta, name: string): ServerPlace | null {
  const field = meta.fields.find((item) => item.name === name);
  if (field !== undefined) return { field };
  const match = /^([^[\].]+)\[(\d+)\](?:\.([^[\].]+))?$/.exec(name);
  const table = meta.fields.find((item) => item.name === match?.[1]);
  if (match === null || table === undefined) return null;
  const column = (table.options?.fields ?? []).find((item) => item.name === match[3]);
  return { field: table, row: Number(match[2]), ...(column === undefined ? {} : { column }) };
}

/** The form field that can show the message; a row as a whole has none. */
function formPath({ field, row, column }: ServerPlace): string | null {
  if (row === undefined) return field.name;
  return column === undefined ? null : `${field.name}.${row}.${column.name}`;
}

/**
 * Some modules only say which row is wrong and name the cell in the message
 * ("Invalid lines[1].rate: must not be negative"): the cell wins there, and
 * the path is dropped, since nobody should read it.
 */
function readFieldError(
  meta: EntityMeta,
  item: FieldValidationError,
): { place: ServerPlace | null; message: string } {
  const named = /^Invalid (\S+): (.+)$/s.exec(item.message);
  const inner = named?.[1] === undefined ? null : serverPlace(meta, named[1]);
  if (inner === null) return { place: serverPlace(meta, item.field), message: item.message };
  return { place: inner, message: named?.[2] ?? item.message };
}

/** A message with the labels of the place it is about. */
function namePlace(
  { field, row, column }: ServerPlace,
  message: string,
  t: I18nContextValue["t"],
): string {
  if (row === undefined) return `${fieldLabel(field)}: ${message}`;
  const cell = column === undefined ? message : `${fieldLabel(column)}: ${message}`;
  return t("form.problem.row", { table: fieldLabel(field), row: row + 1, message: cell });
}

/**
 * Put server field errors on the form, on the cell for a child row, and
 * return the ones that have no place there as text for the form's own error.
 * One that `shown`, the text the caller shows anyway, already says is left
 * out, unless several fields share it: then it needs their names.
 */
export function applyFieldErrors(
  meta: EntityMeta,
  fieldErrors: FieldValidationError[],
  setError: SetServerError,
  t: I18nContextValue["t"],
  shown = "",
): string[] {
  const stray: string[] = [];
  for (const item of fieldErrors) {
    const { place, message } = readFieldError(meta, item);
    const path = place === null ? null : formPath(place);
    if (path !== null) {
      setError(path, { type: "server", message });
      continue;
    }
    const shared = fieldErrors.some((other) => other !== item && other.message === item.message);
    if (shown.includes(message) && !shared) continue;
    stray.push(nameFieldError(meta, item, t));
  }
  return stray;
}

function nameFieldError(
  meta: EntityMeta,
  item: FieldValidationError,
  t: I18nContextValue["t"],
): string {
  const { place, message } = readFieldError(meta, item);
  if (place !== null) return namePlace(place, message, t);
  // "body" is the request, not a field.
  return item.field === "body" ? message : `${item.field}: ${message}`;
}

/** Names of the server's own: a row by its index, or an entity by its key. */
const SERVER_NAME = /\w\[\d+\]|^Invalid \w+\.\w+ document\b/;

/**
 * What the server says about a refused action, with the place if it says no
 * more than that. `null` when its text is written for developers and the
 * field errors say the same: the fields show those, or {@link applyFieldErrors}
 * returns them.
 */
function refusalText(meta: EntityMeta, refused: ApiError, t: I18nContextValue["t"]): string | null {
  if (refused.detail === null) return refused.message;
  if (refused.fieldErrors.length > 0 && SERVER_NAME.test(refused.detail)) return null;
  const only = refused.fieldErrors.length === 1 ? refused.fieldErrors[0] : undefined;
  if (only?.message !== refused.detail) return refused.detail;
  const { place, message } = readFieldError(meta, only);
  return place === null ? message : namePlace(place, message, t);
}

/** 400, or 422 about fields, such as a required one that was emptied. */
function isInvalidInput(refused: ApiError): boolean {
  return refused.status === 400 || (refused.status === 422 && refused.fieldErrors.length > 0);
}

/** Move keyboard focus to the document-status region after an action. */
function focusStatusRegion(): void {
  if (typeof globalThis.document === "undefined") return;
  globalThis.document.getElementById("form-document-status")?.focus();
}

export interface DocumentActionsOptions {
  entity: string;
  meta: EntityMeta;
  initial: Record<string, unknown>;
  /** Fresh document for version sync (adopted when the cache moves). */
  doc: Document | undefined;
  docName: string | null;
  version: number | null;
  documentId: string | null;
  settingsMode?: boolean;
  workflowState?: string | null;
  docstatus?: DocLifecycleStatus | null;
  isSubmittable?: boolean;
  /** A child row is open in its own sheet: keep what is on screen until it closes. */
  rowOpen?: boolean;
  /** Names typed into link fields that still wait for their record. */
  links: PendingLinks;
  reloadDocument: () => Promise<{ data: Document | undefined }>;
}

/** One confirmed action, fully replayable on retry with the same key. */
interface ActionAttempt {
  action: string;
  version: number;
  key: string;
  comment?: string;
  successMessage: string;
  /** Amend answers a different document: adopt nothing, only navigate. */
  adopt: boolean;
  afterSuccess?: (saved: Document) => Promise<void>;
}

/** What the form holds read-only right now. The server enforces the same. */
export interface FormLock {
  /** Every field that cannot be changed for now. */
  fields: ReadonlySet<string>;
  /** Why most or all of the form is read-only: one line above the fields. */
  reason: string | null;
  /** Fields the workflow state alone locks, in a form that is open otherwise. */
  stateFields: ReadonlySet<string>;
  /** Nothing at all can be changed, so there is nothing to save. */
  closed: boolean;
}

export type DocumentActions = ReturnType<typeof useDocumentActions>;

/**
 * Document actions for the generic form (issue #272): submit, cancel and
 * amend plus workflow transitions, with one runner for all of them.
 *
 * The hook owns the form, the lifecycle state, the runner, the retry and
 * the announcement — nothing here remounts when the document version
 * moves (the version-keyed `key` is gone), so results and retries survive
 * refetches. Save-then-submit runs inside one in-flight guard so a second
 * click can never start a duplicate operation.
 */
export function useDocumentActions({
  entity,
  meta,
  initial,
  doc,
  version,
  documentId,
  settingsMode = false,
  workflowState = null,
  docstatus = null,
  isSubmittable = false,
  rowOpen = false,
  links,
  reloadDocument,
}: DocumentActionsOptions) {
  const navigate = useNavigate();
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  const [serverError, setServerError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [currentVersion, setCurrentVersion] = useState<number | null>(version);
  const [transitioning, setTransitioning] = useState(false);
  const [lifecycleStatus, setLifecycleStatus] = useState<DocLifecycleStatus | null>(docstatus);
  const [announcement, setAnnouncement] = useState<string | null>(null);
  const [retryAction, setRetryAction] = useState<(() => Promise<void>) | null>(null);
  // Double clicks never double-submit: the ref guards the race between
  // the first click and the re-render that disables the buttons.
  const actionInFlight = useRef(false);
  // Tracks the adopted cache version so a refetch after our own action
  // (or a realtime hint) never applies the same document twice.
  const syncedVersion = useRef<number | null>(version);
  // Tracks the adopted cache document (identity) for the same-version
  // refresh below; the version effect above keeps it in sync on moves.
  const lastServerDoc = useRef<Document | undefined>(doc);
  // May an update that the edits held back replace what is in the form? Only
  // after the user said so: Discard, their own save or action, or Reload. A
  // form that merely looks clean (typing through the old value) may not.
  const takeHeld = useRef(false);
  // Content baseline of the last adopted server state (editable fields
  // serialized in metadata order). A refetch that only repeats what an
  // earlier adopt already applied — e.g. our own save landing again —
  // must not raise the banner, even when the version moved.
  const serverBaseline = useRef<string | null>(
    doc === undefined ? null : JSON.stringify(documentValues(meta, doc)),
  );
  // Bumped on every failed save or action, so the view can show the problem.
  const [failures, setFailures] = useState(0);
  const noteFailure = (): void => setFailures((count) => count + 1);
  // Bumped on every clean server adopt so attachment widgets rehydrate.
  const [refreshNonce, setRefreshNonce] = useState(0);
  const userId = useSessionStore((state) => state.userId);
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  const roles = useSessionStore((state) => state.roles ?? []);

  // Workflow framing (§16): transitions the caller may take now plus the
  // field locks of the current state. The server re-checks everything —
  // this only decides which buttons and locks the form shows.
  const workflow = settingsMode ? null : (meta.workflow ?? null);
  const allowOnSubmit = useMemo(
    () =>
      new Set(
        meta.fields.filter((field) => field.allow_on_submit === true).map((field) => field.name),
      ),
    [meta],
  );
  const lock = useMemo<FormLock>(() => {
    const open: FormLock = {
      fields: new Set(),
      reason: null,
      stateFields: new Set(),
      closed: false,
    };
    if (documentId === null) return open;
    const all = new Set(meta.fields.map((field) => field.name));
    if (isSubmittable && lifecycleStatus === 2) {
      return {
        ...open,
        fields: all,
        reason: t("form.lifecycle.readonly_cancelled_hint"),
        closed: true,
      };
    }
    const state = workflowState ?? "";
    if (workflow !== null && !canEditInState(workflow, workflowState, roles)) {
      const editors = editRolesOfState(workflow, workflowState);
      const reason =
        editors.length === 0
          ? t("form.lock.state", { state })
          : t("form.lock.state_roles", { state, roles: editors.join(", ") });
      return { ...open, fields: all, reason, closed: true };
    }
    const submitted = isSubmittable && lifecycleStatus === 1;
    const fields = new Set(submitted ? [...all].filter((name) => !allowOnSubmit.has(name)) : []);
    const stateFields = new Set(
      workflow === null
        ? []
        : lockedFieldsForState(workflow, workflowState).filter((name) => !fields.has(name)),
    );
    return {
      fields: new Set([...fields, ...stateFields]),
      reason: submitted ? t("form.lifecycle.readonly_submitted_hint") : null,
      stateFields,
      closed: false,
    };
  }, [
    workflow,
    documentId,
    workflowState,
    roles,
    isSubmittable,
    lifecycleStatus,
    meta,
    allowOnSubmit,
    t,
  ]);

  const schema = useMemo(
    () =>
      buildZodSchema(
        meta,
        {
          required: (label) => t("form.problem.required", { label }),
          number: t("form.problem.number"),
        },
        lock.fields,
      ),
    [meta, t, lock.fields],
  );
  const form = useForm<Record<string, unknown>>({
    resolver: zodResolver(schema),
    defaultValues: initial,
  });
  const {
    handleSubmit,
    setError,
    reset: resetForm,
    formState: { isDirty, isSubmitting, errors, defaultValues: startedFrom },
  } = form;
  const reset = useCallback(
    (values?: Record<string, unknown>): void => {
      // They were typed for the values that go away here, and so was a save
      // or an action that waits for them.
      links.cancelAll();
      resetForm(values);
    },
    [links, resetForm],
  );
  /** A typed name is unsaved input too, though the form's values do not have it yet. */
  const hasTypedLinks = useSyncExternalStore(links.subscribe, links.all).size > 0;
  const [settlingLinks, setSettlingLinks] = useState(false);

  // Server-state adoption (issues 274, 287): refetches land here through
  // the query cache — after our own actions, realtime-hint invalidations
  // and window-focus refetches alike. One decision point for version moves
  // and same-version content moves (related-document writes can move
  // content without moving `version`, e.g. a receipt completing its order
  // through raw SQL). A dirty form is never reset silently: foreign server
  // state raises the changed-on-server banner and keeps the user's edits,
  // with Reload (via `onReload`/`adoptSaved`) or Discard as the way back.
  // Echoes of our own saves, transitions and Reloads (content matches the
  // baseline `adoptSaved` recorded) only sync the version tracking and leave the
  // form alone. Only a clean form adopts foreign state silently, like the
  // old version-keyed remount did — while action state (announcement,
  // retry) survives. The query keeps the document reference on deep-equal
  // refetches (structural sharing), so identity (not the fetch stamp) keys
  // this: identical refetches never raise the banner.
  useEffect(() => {
    if (version === syncedVersion.current && doc === lastServerDoc.current) return;
    // The rows must not change under an open row or a typed name. A dirty form
    // goes on to the banner below; a clean one adopts the new state afterwards.
    if ((rowOpen || hasTypedLinks) && !isDirty) return;
    const versionMoved = version !== syncedVersion.current;
    const heldBack = lastServerDoc.current === undefined;
    lastServerDoc.current = doc;
    if (doc === undefined) {
      syncedVersion.current = version;
      setCurrentVersion(version);
      setRetryAction(null);
      return;
    }
    if (!versionMoved && (settingsMode || documentId === null)) {
      // Settings and new-document forms only follow version moves (every
      // settings write bumps the version); same-version refetches carry
      // nothing new for them.
      return;
    }
    if (
      versionMoved &&
      version !== null &&
      syncedVersion.current !== null &&
      version < syncedVersion.current
    ) {
      // The cache lags behind an adopt we just performed (own save,
      // transition or Reload): the props still carry the pre-adopt
      // document at an older version. Leave the form alone — the fresh
      // refetch echoes the baseline when it lands.
      return;
    }
    const content = JSON.stringify(documentValues(meta, doc));
    if (content === serverBaseline.current) {
      // Echo of an adopted save, transition or Reload (possibly at a newer
      // version after a write that touched no editable field): sync the
      // tracking silently, keep the form (dirty edits stay untouched).
      syncedVersion.current = version;
      setCurrentVersion(version);
      setRetryAction(null);
      // The held-back change was taken back, or was the user's own save.
      if (heldBack) setConflict(false);
      const nextStatus = docStatusOf(doc);
      if (nextStatus !== null) setLifecycleStatus(nextStatus);
      return;
    }
    if (isDirty || (heldBack && !takeHeld.current)) {
      takeHeld.current = false;
      // Someone else moved the server state under a dirty form: banner,
      // keep the edits. `currentVersion` stays stale so the next save 409s
      // instead of silently overwriting their changes. The document counts
      // as not taken yet, and waits for `takeHeld`.
      lastServerDoc.current = undefined;
      setConflict(true);
      return;
    }
    syncedVersion.current = version;
    setCurrentVersion(version);
    setRetryAction(null);
    reset(documentValues(meta, doc));
    // Their state is on screen now, also when it arrived after a Discard.
    setConflict(false);
    serverBaseline.current = content;
    const nextStatus = docStatusOf(doc);
    if (nextStatus !== null) setLifecycleStatus(nextStatus);
    // Same-version adopts leave `currentVersion` unchanged, so bump the
    // nonce so attachment widgets rehydrate the adopted raw ids.
    if (!versionMoved) setRefreshNonce((nonce) => nonce + 1);
  }, [version, doc, settingsMode, documentId, isDirty, rowOpen, hasTypedLinks, meta, reset]);

  // An invalid workflow blocks every move until an administrator fixes it.
  const workflowProblem = settingsMode ? null : (meta.workflow_problem ?? null);
  const docForConditions = useMemo(
    () => ({ ...initial, workflow_state: workflowState, docstatus: lifecycleStatus }),
    [initial, workflowState, lifecycleStatus],
  );
  const transitions = useMemo(
    () =>
      workflow === null || workflowProblem !== null || documentId === null
        ? []
        : availableTransitions(workflow, docForConditions, roles),
    [workflow, workflowProblem, documentId, docForConditions, roles],
  );
  // Caller rights from entity metadata (issue #272): absent on older
  // backends and unstubbed fixtures, which keep today's behavior.
  const callerRights = meta.caller_rights ?? null;
  // The server refuses the plain Submit under a workflow, and the plain
  // Cancel when the workflow cancels: its transitions are the buttons then.
  const canSubmit = workflow === null && (callerRights?.submit ?? true);
  const canCancel =
    workflowProblem === null &&
    (workflow === null || !cancelsByTransition(workflow)) &&
    (callerRights?.cancel ?? true);
  const canAmend = callerRights?.create ?? true;

  function adoptSaved(saved: Document, fallbackVersion: number): void {
    const nextVersion: unknown = saved.version;
    const resolved = typeof nextVersion === "number" ? nextVersion : fallbackVersion;
    syncedVersion.current = resolved;
    takeHeld.current = true;
    // NOTE: lastServerDoc intentionally still tracks the *cache* identity
    // (not `saved`): the query cache keeps the pre-save document until the
    // next refetch, and pointing the ref at `saved` would make this very
    // effect immediately re-adopt the stale cache. The content baseline
    // below is what recognizes our own save when it lands again.
    serverBaseline.current = JSON.stringify(documentValues(meta, saved));
    setCurrentVersion(resolved);
    const nextStatus = docStatusOf(saved);
    if (nextStatus !== null) setLifecycleStatus(nextStatus);
    reset(documentValues(meta, saved));
    clearLinkLabelCache();
  }

  async function invalidateAfterAction(): Promise<void> {
    // Every resource list/detail (linked documents included) plus this
    // document's timeline and comments: the status badge never goes stale.
    await queryClient.invalidateQueries({ queryKey: resourceKeys.all });
    if (documentId !== null) {
      await queryClient.invalidateQueries({
        queryKey: activityKeys.timeline(entity, documentId),
      });
      await queryClient.invalidateQueries({
        queryKey: activityKeys.comments(entity, documentId),
      });
    }
  }

  /**
   * The shared runner: one idempotency key per user-confirmed attempt,
   * 409 reuses the conflict banner and changes nothing, 400 and a 422 with
   * field errors show the server message and map them onto the form, other
   * API errors show the server message, and
   * only a real network failure offers a retry — replaying the whole
   * confirmed attempt (version, key, reason, post-step) with the SAME key.
   */
  async function performAction(attempt: ActionAttempt): Promise<Document | null> {
    if (documentId === null) return null;
    setTransitioning(true);
    setServerError(null);
    setRetryAction(null);
    try {
      const saved = await getApi().runTransition(
        entity,
        documentId,
        attempt.action,
        {
          version: attempt.version,
          ...(attempt.comment !== undefined ? { comment: attempt.comment } : {}),
        },
        { idempotencyKey: attempt.key },
      );
      if (attempt.adopt) adoptSaved(saved, attempt.version);
      await invalidateAfterAction();
      pushToast({ title: attempt.successMessage, variant: "success" });
      setAnnouncement(attempt.successMessage);
      focusStatusRegion();
      await attempt.afterSuccess?.(saved);
      return saved;
    } catch (caught) {
      noteFailure();
      if (caught instanceof ApiError) {
        const hasFieldErrors = caught.fieldErrors.length > 0;
        if (caught.status === 409 && !hasFieldErrors) {
          setConflict(true);
          return null;
        }
        if (isInvalidInput(caught) || (caught.status === 409 && hasFieldErrors)) {
          const refusal = refusalText(meta, caught, t);
          const stray = applyFieldErrors(meta, caught.fieldErrors, setError, t, refusal ?? "");
          // Also for a field error: the layout may not show the field. Without
          // a text of its own the form names such a field itself, as after a save.
          const texts = [refusal, ...stray].filter((text) => text !== null);
          setServerError(texts.length === 0 ? null : texts.join(" "));
          return null;
        }
        // 403 without the right (record rules, shares), 404, 5xx:
        // the server message stands, and there is nothing to retry.
        setServerError(
          refusalText(meta, caught, t) ??
            caught.fieldErrors.map((item) => nameFieldError(meta, item, t)).join(" "),
        );
        return null;
      }
      setServerError(t("form.lifecycle.network_failed"));
      const retry = async (): Promise<void> => {
        await runGuarded(attempt);
      };
      setRetryAction(() => retry);
      return null;
    } finally {
      setTransitioning(false);
    }
  }

  async function runGuarded(attempt: ActionAttempt): Promise<Document | null> {
    if (actionInFlight.current) return null;
    actionInFlight.current = true;
    try {
      return await performAction(attempt);
    } finally {
      actionInFlight.current = false;
    }
  }

  function attemptFor(
    action: string,
    overrides?: Partial<ActionAttempt> & { afterSuccess?: (saved: Document) => Promise<void> },
  ): ActionAttempt | null {
    if (documentId === null || currentVersion === null) return null;
    return {
      action,
      version: overrides?.version ?? currentVersion,
      key: overrides?.key ?? newIdempotencyKey(),
      ...(overrides?.comment !== undefined ? { comment: overrides.comment } : {}),
      successMessage: overrides?.successMessage ?? t("form.lifecycle.transition_done", { action }),
      adopt: overrides?.adopt ?? true,
      ...(overrides?.afterSuccess !== undefined ? { afterSuccess: overrides.afterSuccess } : {}),
    };
  }

  async function onTransition(action: string, comment?: string): Promise<void> {
    if (actionInFlight.current) return;
    actionInFlight.current = true;
    try {
      const version = isDirty || hasTypedLinks ? await saveEdits() : currentVersion;
      if (version === null) return;
      const attempt = attemptFor(action, {
        version,
        ...(comment !== undefined ? { comment } : {}),
      });
      if (attempt !== null) await performAction(attempt);
    } finally {
      actionInFlight.current = false;
    }
  }

  /**
   * Nothing is saved without what was typed: waits for the searches of typed
   * names. `false` when one found no clear match; its field says so then. Also
   * `false`, with nothing to say, when the edits were given up meanwhile
   * (Discard, Reload, leaving): whoever waits here must not go on then.
   *
   * What goes on after `true` still uses the version of the moment it was
   * asked for. An update that came in meanwhile is refused as a conflict.
   */
  async function linksSettled(): Promise<boolean> {
    if (!hasTypedLinks) return true;
    // One save or action waits already.
    if (settlingLinks) return false;
    setSettlingLinks(true);
    const outcome = await links.settled();
    setSettlingLinks(false);
    if (outcome === "open") noteFailure();
    return outcome === "found";
  }

  /** The Save button, and Enter in a field. */
  async function save(event?: SyntheticEvent): Promise<void> {
    event?.preventDefault();
    if (!(await linksSettled())) return;
    await handleSubmit(onSubmit, noteFailure)();
  }

  /**
   * First step of every action on the document: the server acts on what it
   * has stored, so edits in the form are checked and saved before. Resolves
   * to the version to act on, or null when they could not be saved; the
   * action must not run then.
   */
  async function saveEdits(): Promise<number | null> {
    if (!(await linksSettled())) return null;
    const values = await new Promise<Record<string, unknown> | null>((resolve) => {
      void handleSubmit(
        (valid) => resolve(valid),
        () => resolve(null),
      )();
    });
    if (values === null) {
      noteFailure();
      return null;
    }
    // A typed name may have become a value just now, after this render.
    if (!isDirty && !hasTypedLinks) return currentVersion;
    // The fields stay locked until the action is through: it replaces them.
    setTransitioning(true);
    const saved = await saveDocument(values);
    if (saved === null) {
      setTransitioning(false);
      noteFailure();
      return null;
    }
    return typeof saved.version === "number" ? saved.version : currentVersion;
  }

  /**
   * Persist the form (the Save button path): submitted documents accept
   * only `allow_on_submit` fields, cancelled documents refuse everything.
   * Returns the saved document, or null when nothing was written — the
   * submit flow aborts on null instead of posting a stale version.
   */
  async function saveDocument(values: Record<string, unknown>): Promise<Document | null> {
    setServerError(null);
    const changes = submitPayload(meta, values, startedFrom ?? initial);
    const payload = Object.fromEntries(
      Object.entries(changes).filter(([name]) => !lock.fields.has(name)),
    );
    try {
      if (!settingsMode && documentId === null) {
        const created = await getApi().createDocument(entity, payload);
        pushToast({ title: t("form.lifecycle.saved"), variant: "success" });
        return created;
      }
      if (currentVersion === null) {
        setServerError(t("form.lifecycle.no_version"));
        return null;
      }
      if (isSubmittable && lifecycleStatus === 2) {
        setServerError(t("form.lifecycle.readonly_cancelled_hint"));
        return null;
      }
      const saved = settingsMode
        ? await getApi().patchSettings(entity, { ...payload, version: currentVersion })
        : await getApi().updateDocument(entity, documentId as string, {
            ...payload,
            version: currentVersion,
          });
      adoptSaved(saved, currentVersion);
      // Only now: a save that fails leaves a held-back update to warn about.
      setConflict(false);
      if (settingsMode) {
        // What a field says about the saved settings follows them.
        void queryClient.invalidateQueries({ queryKey: settingsKeys.document(entity) });
      }
      pushToast({ title: t("form.lifecycle.saved"), variant: "success" });
      return saved;
    } catch (caught) {
      if (caught instanceof ApiError && isInvalidInput(caught)) {
        const stray = applyFieldErrors(meta, caught.fieldErrors, setError, t);
        if (stray.length > 0) setServerError(stray.join(" "));
        else if (caught.fieldErrors.length === 0) setServerError(caught.message);
        return null;
      }
      if (caught instanceof ApiError && caught.status === 409) {
        if (caught.fieldErrors.length > 0) {
          const stray = applyFieldErrors(meta, caught.fieldErrors, setError, t);
          if (stray.length > 0) setServerError(stray.join(" "));
          return null;
        }
        setConflict(true);
        return null;
      }
      setServerError(caught instanceof Error ? caught.message : t("form.lifecycle.save_failed"));
      return null;
    }
  }

  /** Save button path: keep the `Promise<void>` shape so `isSubmitting` tracks the flight. */
  async function onSubmit(values: Record<string, unknown>): Promise<void> {
    const saved = await saveDocument(values);
    if (saved === null) {
      noteFailure();
      return;
    }
    if (!settingsMode && documentId === null) {
      const id: unknown = saved.id;
      if (typeof id === "string" && id !== "") {
        // Saved just now, on the way to its own page: nothing to ask about.
        forgetUnsavedChanges();
        void navigate(`/app/${entity}/${encodeURIComponent(id)}`, { replace: true });
      }
    }
  }

  /**
   * Confirmed lifecycle action: submit and cancel save unsaved changes
   * first (one explicit step inside a single in-flight guard), cancel posts an
   * optional reason as a comment, amend navigates to the created draft
   * without touching this document's form.
   */
  async function onLifecycleAction(
    action: "submit" | "cancel" | "amend",
    options?: { reason?: string },
  ): Promise<void> {
    if (documentId === null || currentVersion === null) {
      setServerError(t("form.lifecycle.no_version"));
      noteFailure();
      return;
    }
    if (actionInFlight.current) return;
    actionInFlight.current = true;
    try {
      if (action === "submit") {
        // Also without edits: a draft may lack what submitting requires.
        const version = await saveEdits();
        if (version === null) return;
        const attempt = attemptFor("submit", {
          version,
          successMessage: t("form.lifecycle.submitted"),
        });
        if (attempt === null) return;
        await performAction(attempt);
        return;
      }
      if (action === "cancel") {
        const reason = options?.reason?.trim() ?? "";
        const version = isDirty || hasTypedLinks ? await saveEdits() : currentVersion;
        if (version === null) return;
        const attempt = attemptFor("cancel", {
          version,
          successMessage: t("form.lifecycle.cancelled"),
          ...(reason === ""
            ? {}
            : {
                afterSuccess: async () => {
                  try {
                    await getApi().createComment(entity, documentId, { body: reason });
                    await queryClient.invalidateQueries({
                      queryKey: activityKeys.comments(entity, documentId),
                    });
                    await queryClient.invalidateQueries({
                      queryKey: activityKeys.timeline(entity, documentId),
                    });
                  } catch {
                    // The cancel already succeeded: say so, and say the
                    // reason was lost instead of toasting success twice.
                    pushToast({
                      title: t("form.lifecycle.reason_failed"),
                      variant: "error",
                    });
                  }
                },
              }),
        });
        if (attempt === null) return;
        await performAction(attempt);
        return;
      }
      const attempt = attemptFor("amend", {
        successMessage: t("form.lifecycle.amended"),
        adopt: false,
        afterSuccess: (saved) => {
          const nextId: unknown = saved.id;
          if (typeof nextId === "string" && nextId !== "") {
            void navigate(`/app/${entity}/${encodeURIComponent(nextId)}`, { replace: false });
          }
          return Promise.resolve();
        },
      });
      if (attempt === null) return;
      await performAction(attempt);
    } finally {
      actionInFlight.current = false;
    }
  }

  /** For Discard: the edits are given up, so a held-back update may come in. */
  function takeHeldUpdate(): void {
    takeHeld.current = true;
  }

  async function onReload(): Promise<void> {
    // The edits go as soon as the answer is here: too late to save them.
    links.stopWaiting();
    setServerError(null);
    setRetryAction(null);
    const { data } = await reloadDocument();
    // A failed reload keeps the edits and the banner.
    if (data !== undefined) {
      setConflict(false);
      adoptSaved(data, data.version as number);
    }
  }

  return {
    form,
    save,
    setError,
    reset,
    isDirty: isDirty || hasTypedLinks,
    isSubmitting: isSubmitting || settlingLinks,
    // A running save writes the values anyway: nothing to take back yet. One
    // that still waits for a search has sent nothing, and Discard calls it off.
    canDiscard: (isDirty || hasTypedLinks) && !isSubmitting && !transitioning,
    errors,
    serverError,
    setServerError,
    failures,
    noteFailure,
    conflict,
    currentVersion,
    transitioning,
    lifecycleStatus,
    announcement,
    retryAction,
    refreshNonce,
    userId,
    roles,
    workflow,
    workflowProblem,
    transitions,
    lock,
    allowOnSubmit,
    callerRights,
    canSubmit,
    canCancel,
    canAmend,
    runGuarded,
    onTransition,
    onLifecycleAction,
    onReload,
    takeHeldUpdate,
  };
}

export type { WorkflowTransition };
