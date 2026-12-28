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
  isAnswerGone,
  isOutcomeUnknown,
  isVersionConflict,
  lockedFieldsForState,
  metaKeys,
  recordOf,
  RepeatSafeUpdate,
  RepeatSafeWrite,
  resourceKeys,
  settingsKeys,
  useI18n,
  useSessionStore,
  useUiStore,
  WentThroughOutOfSight,
  workflowStateDef,
  forgetUnsavedChanges,
  type CommentItem,
  type Document,
  type EntityMeta,
  type FieldDef,
  type FieldValidationError,
  type I18nContextValue,
  type WorkflowTransition,
  isEditable,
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
import { recordPath } from "../app/recordPath.js";
import { useSessionProblem } from "../app/session.js";
import { sessionTenantsKey } from "../app/useTenantMemberships.js";
import { failureToRepeat, isSuspension } from "../engine/writeFailure.js";
import { ModuleWrites } from "./moduleWrites.js";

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
 * about it. `writes` knows what widgets did to other fields, see {@link ModuleWrites}.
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
  writes: ModuleWrites = new ModuleWrites(),
): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const field of meta.fields) {
    if (!isEditable(field) || writes.isUnknown(field.name)) continue;
    const value = wireValue(field, values[field.name]);
    if (!isEmpty(field, value)) payload[field.name] = value;
    else if (!isEmpty(field, before[field.name]) || writes.isFilled(field.name)) {
      payload[field.name] = null;
    }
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

/** A value as the API gets it, to compare: a file and its id are the same. */
function wireText(field: FieldDef, value: unknown): string {
  return JSON.stringify(wireValue(field, value) ?? null);
}

/** The rows of a table field without its read-only columns. */
function editableRows(field: FieldDef, value: unknown): unknown {
  const locked = new Set(
    (field.options?.fields ?? [])
      .filter((column) => !isEditable(column))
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
function focusStatusRegion(options?: FocusOptions): void {
  if (typeof globalThis.document === "undefined") return;
  globalThis.document.getElementById("form-document-status")?.focus(options);
}

/** Whether the focus has no place any more: what had it is gone, or cannot be used now. */
function isFocusLost(): boolean {
  const at = globalThis.document.activeElement;
  return at === null || at === globalThis.document.body || at.matches(":disabled");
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
  /** Whether the user may change what the form shows; `null` while nobody knows. */
  mayWrite: boolean | null;
  /** A child row is open in its own sheet: keep what is on screen until it closes. */
  rowOpen?: boolean;
  /** Names typed into link fields that still wait for their record. */
  links: PendingLinks;
  reloadDocument: () => Promise<{ data: Document | undefined }>;
}

/** What an action on the document sends. */
interface ActionContent {
  version: number;
  comment?: string;
}

/** One confirmed action. */
interface ActionAttempt {
  action: string;
  content: ActionContent;
  successMessage: string;
  /** Amend answers a different document: adopt nothing, only navigate. */
  adopt: boolean;
  afterSuccess?: (saved: Document) => Promise<void>;
  /** The same wish once more, from the start: with whatever was edited since. */
  startOver: StartOver;
}

type LifecycleAction = "submit" | "cancel" | "amend";
type StartOver =
  | { kind: "lifecycle"; action: LifecycleAction; reason?: string }
  | { kind: "transition"; action: string; comment?: string };

/** What the button next to a failure does, and why it is offered: "Try again", but for one case. */
type Retry = { text: string } & (
  | { what: "save" }
  /** A new record that is there already, and was changed by somebody else: goes there. */
  | { what: "open"; path: string }
  /** Nothing was done. */
  | { what: "startOver"; wish: StartOver }
  /** Nobody knows whether it was done: asks for the answer, and changes nothing else until then. */
  | { what: "ask"; attempt: ActionAttempt }
);

/** Changes to a saved record, or to the settings. */
function updatesOf(
  entity: string,
  id: string | null,
): RepeatSafeUpdate<Record<string, unknown>, Document> {
  return new RepeatSafeUpdate(
    (values, version, idempotencyKey) =>
      id === null
        ? getApi().patchSettings(entity, { ...values, version }, { idempotencyKey })
        : getApi().updateDocument(entity, id, { ...values, version }, { idempotencyKey }),
    () => (id === null ? getApi().getSettings(entity) : getApi().getDocument(entity, id)),
  );
}

/** Whether the value of a field is an edit that something sent or stored does not have. */
type IsEdit = (field: FieldDef, value: unknown) => boolean;

/** A new record, of which an earlier attempt without an answer had gone through after all. */
interface CreatedEarlier {
  record: Document;
  /** What the record was made of, with the changes since. */
  sent: Record<string, unknown>;
  /** What in the form is newer than that. */
  isEdit: IsEdit;
  updates: RepeatSafeUpdate<Record<string, unknown>, Document>;
  told: boolean;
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
  mayWrite,
  rowOpen = false,
  links,
  reloadDocument,
}: DocumentActionsOptions) {
  const navigate = useNavigate();
  const { t, roleLabel } = useI18n();
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  const [serverError, setServerError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [currentVersion, setCurrentVersion] = useState<number | null>(version);
  const [transitioning, setTransitioning] = useState(false);
  const [lifecycleStatus, setLifecycleStatus] = useState<DocLifecycleStatus | null>(docstatus);
  const [announcement, setAnnouncement] = useState<string | null>(null);
  const [retry, setRetry] = useState<Retry | null>(null);
  // The notice above the form says what is wrong, and when it is over.
  const isSuspended = useSessionProblem() === "suspended";
  /** An action's answer is still to come: it stands, whatever the form shows meanwhile. */
  const dropRetry = useCallback(
    () => setRetry((current) => (current?.what === "ask" ? current : null)),
    [],
  );
  // One wish, one key: whatever is repeated or changed until there is an
  // answer, it takes effect once.
  const [creation] = useState(
    () =>
      new RepeatSafeWrite<Record<string, unknown>, Document>(
        (values, idempotencyKey) => getApi().createDocument(entity, values, { idempotencyKey }),
        (record) => getApi().getDocument(record.entity, record.id),
      ),
  );
  const createdEarlier = useRef<CreatedEarlier | null>(null);
  /**
   * The fields that could be edited at some time. One that is closed since may
   * hold text that nobody saved; one that never was open holds none.
   */
  const onceOpen = useRef(new Set<string>());
  /** An earlier save was found, and what was typed after it is on its way. */
  const [sendingRest, setSendingRest] = useState(false);
  /** For each content that was sent: what in the form is newer. */
  const editsAfter = useRef(new WeakMap<Record<string, unknown>, IsEdit>());
  const [updates] = useState(() => updatesOf(entity, settingsMode ? null : documentId));
  const actionWrites = useRef(new Map<string, RepeatSafeWrite<ActionContent, Document>>());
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
  // Caller rights from entity metadata (issue #272): absent on older
  // backends and unstubbed fixtures, which keep today's behavior.
  const callerRights = meta.caller_rights ?? null;
  const canAmend = callerRights?.create ?? true;
  const cancelledReason = t(
    canAmend ? "form.lifecycle.readonly_cancelled_hint" : "form.lifecycle.readonly_cancelled",
  );
  /** Whether an action was sent and nobody knows what came of it. */
  const unsettled = retry?.what === "ask";
  const lock = useMemo<FormLock>(() => {
    const open: FormLock = {
      fields: new Set(),
      reason: null,
      stateFields: new Set(),
      closed: false,
    };
    const all = new Set(meta.fields.map((field) => field.name));
    if (settingsMode || documentId === null) {
      if (mayWrite !== false) return open;
      const reason = t(settingsMode ? "form.lock.no_write" : "form.lock.no_create");
      return { ...open, fields: all, reason, closed: true };
    }
    if (unsettled) {
      // The action may have closed the document: an edit might never be saved.
      return { ...open, fields: all, reason: t("form.lock.unsettled"), closed: true };
    }
    if (isSubmittable && lifecycleStatus === 2) {
      return { ...open, fields: all, reason: cancelledReason, closed: true };
    }
    if (mayWrite === null) {
      return { ...open, fields: all, reason: t("form.lock.unknown"), closed: true };
    }
    if (!mayWrite) {
      return { ...open, fields: all, reason: t("form.lock.no_write"), closed: true };
    }
    const state = workflowStateDef(workflow, workflowState)?.label ?? workflowState ?? "";
    if (workflow !== null && !canEditInState(workflow, workflowState, roles)) {
      const editors = editRolesOfState(workflow, workflowState);
      const reason =
        editors.length === 0
          ? t("form.lock.state", { state })
          : t("form.lock.state_roles", { state, roles: editors.map(roleLabel).join(", ") });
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
    settingsMode,
    documentId,
    mayWrite,
    workflowState,
    roles,
    isSubmittable,
    lifecycleStatus,
    meta,
    allowOnSubmit,
    unsettled,
    cancelledReason,
    t,
    roleLabel,
  ]);
  useEffect(() => {
    for (const field of meta.fields) {
      if (isEditable(field) && !lock.fields.has(field.name)) onceOpen.current.add(field.name);
    }
  }, [meta, lock.fields]);

  // The button or field with the focus may be of no use on a form that closes.
  const wasClosed = useRef(lock.closed);
  useEffect(() => {
    if (lock.closed && !wasClosed.current && isFocusLost()) {
      focusStatusRegion({ preventScroll: true });
    }
    wasClosed.current = lock.closed;
  }, [lock.closed]);
  // So may "Try again", which goes when it is pressed.
  const offersRetry = retry !== null;
  const offeredRetry = useRef(offersRetry);
  useEffect(() => {
    if (!offersRetry && offeredRetry.current && isFocusLost()) {
      focusStatusRegion({ preventScroll: true });
    }
    offeredRetry.current = offersRetry;
  }, [offersRetry]);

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
    formState: { isDirty, isSubmitting, errors },
  } = form;
  /** What the form started from, also for work that goes on after a save took over other values. */
  const startedFrom = useRef(initial);
  const [writes] = useState(() => new ModuleWrites());
  const reset = useCallback(
    (values?: Record<string, unknown>, keep?: ReadonlySet<string>): void => {
      if (values !== undefined) startedFrom.current = values;
      writes.forget(keep);
      // They were typed for the values that go away here, and so was a save
      // or an action that waits for them.
      links.cancelAll();
      resetForm(values);
    },
    [links, resetForm, writes],
  );
  /** A typed name is unsaved input too, though the form's values do not have it yet. */
  const hasTypedLinks = useSyncExternalStore(links.subscribe, links.all).size > 0;
  const [settlingLinks, setSettlingLinks] = useState(false);

  // The form is disabled while it saves, and the browser takes the focus off
  // what is disabled. It goes back to where the save was started.
  const savedFrom = useRef<Element | null>(null);
  const saving = isSubmitting || settlingLinks || sendingRest;
  useEffect(() => {
    const started = savedFrom.current;
    if (saving || started === null) return;
    savedFrom.current = null;
    if (!isFocusLost()) return;
    if (started instanceof HTMLElement) started.focus({ preventScroll: true });
    if (isFocusLost()) focusStatusRegion({ preventScroll: true });
  }, [saving]);

  /**
   * Take over what the server has stored. `isEdit` tells which fields hold
   * edits that are not part of it; those stay in the form.
   */
  const adoptSaved = useCallback(
    (saved: Document, fallbackVersion: number, isEdit: IsEdit = () => false): void => {
      const nextVersion: unknown = saved.version;
      const resolved = typeof nextVersion === "number" ? nextVersion : fallbackVersion;
      const values = documentValues(meta, saved);
      syncedVersion.current = resolved;
      takeHeld.current = true;
      // NOTE: lastServerDoc intentionally still tracks the *cache* identity
      // (not `saved`): the query cache keeps the pre-save document until the
      // next refetch, and pointing the ref at `saved` would make this very
      // effect immediately re-adopt the stale cache. The content baseline
      // below is what recognizes our own save when it lands again.
      serverBaseline.current = JSON.stringify(values);
      setCurrentVersion(resolved);
      const nextStatus = docStatusOf(saved);
      if (nextStatus !== null) setLifecycleStatus(nextStatus);
      const edits = meta.fields
        .map((field) => ({ field, value: form.getValues<string>(field.name) }))
        .filter(({ field, value }) => isEdit(field, value));
      reset(values, new Set(edits.map(({ field }) => field.name)));
      for (const { field, value } of edits) {
        form.setValue(field.name, value, { shouldDirty: true });
      }
      // Nothing is left that was typed before: this is the record loaded anew.
      if (edits.length === 0 && updates.wasErased) updates.forget();
      clearLinkLabelCache();
    },
    [form, meta, reset, updates],
  );
  /** Whether a save would send the field now. */
  function canSend(field: FieldDef): boolean {
    return isEditable(field) && !lock.fields.has(field.name);
  }
  /**
   * {@link adoptSaved}'s `isEdit` for what a request sent now does not have:
   * later changes, and text in fields that were closed before.
   *
   * Which fields those are is settled now, with their columns. The right to
   * change them may be gone by the time that somebody asks, and the text in
   * them is no less unsaved then.
   */
  function editsFromNowOn(): IsEdit {
    const sent = new Map(
      meta.fields
        .filter((field) => onceOpen.current.has(field.name))
        .map((field) => {
          const value: unknown = canSend(field)
            ? form.getValues(field.name)
            : startedFrom.current[field.name];
          return [field.name, { field, text: wireText(field, value) }];
        }),
    );
    return ({ name }, value) => {
      const before = sent.get(name);
      return before !== undefined && wireText(before.field, value) !== before.text;
    };
  }
  /** The fields that hold such an edit. */
  function fieldsWith(isEdit: IsEdit): FieldDef[] {
    return meta.fields.filter((field) => isEdit(field, form.getValues(field.name)));
  }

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
      dropRetry();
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
      // Of an attempt without an answer this says nothing.
      if (!updates.isOpen) dropRetry();
      // The held-back change was taken back, or was the user's own save.
      if (heldBack && !updates.wasErased) setConflict(false);
      const nextStatus = docStatusOf(doc);
      if (nextStatus !== null) setLifecycleStatus(nextStatus);
      return;
    }
    if (isDirty && updates.isOpen) {
      // Whose change this is, the API tells at the next save: the user's own,
      // whose answer got lost, or somebody else's. The edits stay until then.
      takeHeld.current = false;
      lastServerDoc.current = undefined;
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
    dropRetry();
    updates.forget();
    reset(documentValues(meta, doc));
    // Their state is on screen now, also when it arrived after a Discard.
    setConflict(false);
    serverBaseline.current = content;
    const nextStatus = docStatusOf(doc);
    if (nextStatus !== null) setLifecycleStatus(nextStatus);
    // Same-version adopts leave `currentVersion` unchanged, so bump the
    // nonce so attachment widgets rehydrate the adopted raw ids.
    if (!versionMoved) setRefreshNonce((nonce) => nonce + 1);
  }, [
    version,
    doc,
    settingsMode,
    documentId,
    isDirty,
    rowOpen,
    hasTypedLinks,
    meta,
    reset,
    updates,
    dropRetry,
  ]);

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
  // The server refuses the plain Submit under a workflow, and the plain
  // Cancel when the workflow cancels: its transitions are the buttons then.
  const canSubmit = workflow === null && (callerRights?.submit ?? true);
  const canCancel =
    workflowProblem === null &&
    (workflow === null || !cancelsByTransition(workflow)) &&
    (callerRights?.cancel ?? true);

  /** The person's time zone can come from a company, by way of the memberships. */
  function refreshMemberships(): void {
    if (entity !== "core.Company") return;
    void queryClient.invalidateQueries({ queryKey: sessionTenantsKey });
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
   * Ask again what the user may do here: a save can take the record out of
   * their own reach, and a refusal says that something has changed.
   */
  function askForRights(): void {
    void queryClient.invalidateQueries({
      queryKey:
        settingsMode || documentId === null
          ? metaKeys.entity(entity)
          : resourceKeys.rights(entity, documentId),
    });
  }

  /** One key per action until it has an answer. */
  function actionWrite(action: string): RepeatSafeWrite<ActionContent, Document> {
    const write =
      actionWrites.current.get(action) ??
      new RepeatSafeWrite<ActionContent, Document>(
        (content, idempotencyKey) =>
          getApi().runTransition(entity, documentId ?? "", action, content, { idempotencyKey }),
        (record) => getApi().getDocument(record.entity, record.id),
      );
    actionWrites.current.set(action, write);
    return write;
  }

  /**
   * The shared runner. A 409 reuses the conflict banner and changes nothing,
   * 400 and a 422 with field errors show the server message and map them
   * onto the form. After a write at the same moment nothing was done, and
   * "Try again" starts over; without an answer it asks for that answer.
   */
  async function performAction(attempt: ActionAttempt): Promise<Document | null> {
    if (documentId === null) return null;
    setTransitioning(true);
    setServerError(null);
    setRetry(null);
    const isEdit = editsFromNowOn();
    try {
      const { answer: saved } = await actionWrite(attempt.action).run(attempt.content);
      if (attempt.adopt) adoptSaved(saved, attempt.content.version, isEdit);
      await invalidateAfterAction();
      pushToast({ title: attempt.successMessage, variant: "success" });
      setAnnouncement(attempt.successMessage);
      focusStatusRegion();
      await attempt.afterSuccess?.(saved);
      return saved;
    } catch (caught) {
      noteFailure();
      if (isAnswerGone(caught)) {
        // Done, but with another version or comment: Reload shows what is stored.
        actionWrites.current.delete(attempt.action);
        setServerError(t("write.answer_gone"));
        setConflict(true);
        return null;
      }
      if (isVersionConflict(caught)) {
        setConflict(true);
        return null;
      }
      if (caught instanceof WentThroughOutOfSight) {
        pushToast({ title: caught.detail ?? caught.message, variant: "success", stays: true });
        lookAgain();
        return null;
      }
      const { isOpen } = actionWrite(attempt.action);
      if (isSuspension(caught)) {
        // What came of an earlier attempt is still to be asked.
        if (isOpen) setRetry({ what: "ask", attempt, text: t("write.unanswered") });
        return null;
      }
      const again = failureToRepeat(caught, t);
      if (again !== null) {
        setRetry(
          isOpen
            ? { what: "ask", attempt, text: again }
            : { what: "startOver", wish: attempt.startOver, text: again },
        );
        return null;
      }
      const refused = caught as ApiError;
      if (refused.status === 403) askForRights();
      const refusal = refusalText(meta, refused, t);
      if (isInvalidInput(refused) || refused.status === 409) {
        const stray = applyFieldErrors(meta, refused.fieldErrors, setError, t, refusal ?? "");
        // Also for a field error: the layout may not show the field. Without
        // a text of its own the form names such a field itself, as after a save.
        const texts = [refusal, ...stray].filter((text) => text !== null);
        setServerError(texts.length === 0 ? null : texts.join(" "));
        return null;
      }
      // 403 without the right (record rules, shares), 404, 5xx: the server
      // message stands, and there is nothing to retry.
      setServerError(
        refusal ?? refused.fieldErrors.map((item) => nameFieldError(meta, item, t)).join(" "),
      );
      return null;
    } finally {
      setTransitioning(false);
    }
  }

  async function tryAgain(): Promise<void> {
    if (retry === null) return;
    if (retry.what === "save") return save();
    if (retry.what === "open") return void navigate(retry.path);
    if (retry.what === "startOver") {
      const { wish } = retry;
      return wish.kind === "lifecycle"
        ? onLifecycleAction(wish.action, wish)
        : onTransition(wish.action, wish.comment);
    }
    if (actionInFlight.current) return;
    actionInFlight.current = true;
    try {
      await performAction(retry.attempt);
    } finally {
      actionInFlight.current = false;
    }
  }

  async function onTransition(action: string, comment?: string): Promise<void> {
    if (actionInFlight.current) return;
    actionInFlight.current = true;
    try {
      const version = isDirty || hasTypedLinks ? await saveEdits() : currentVersion;
      if (version === null) return;
      const step = transitions.find((transition) => transition.name === action);
      await performAction({
        action,
        content: { version, ...(comment !== undefined ? { comment } : {}) },
        successMessage: t("form.lifecycle.transition_done", { action: step?.label ?? action }),
        adopt: true,
        startOver: { kind: "transition", action, ...(comment !== undefined ? { comment } : {}) },
      });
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
    savedFrom.current = globalThis.document.activeElement;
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
    setRetry(null);
    const payload = sendable(values, startedFrom.current);
    const earlierSave = { isStored: false };
    if (wasErased()) {
      const found = createdEarlier.current;
      if (found === null) setConflict(true);
      else offerRecord(found, t("write.earlier_changed"));
      return null;
    }
    try {
      if (!settingsMode && documentId === null) return await saveNew(payload, values);
      if (currentVersion === null) {
        setServerError(t("form.lifecycle.no_version"));
        return null;
      }
      if (isKeptFrom(updates.waiting)) return await settleUpdate(currentVersion);
      if (isSubmittable && lifecycleStatus === 2) {
        setServerError(cancelledReason);
        return null;
      }
      let isEdit = noteSent(payload);
      const closed = fieldsWith(isEdit);
      const saved = await updates.run(payload, currentVersion, (stored, sent) => {
        earlierSave.isStored = true;
        const later = new Set(fieldsWith(editsSince(sent).isEdit).map((field) => field.name));
        adoptSaved(stored, currentVersion, (field) => later.has(field.name));
        refreshMemberships();
        setConflict(false);
        // The other fields hold what the server made of that save, such as a
        // new total: nobody typed it, and what was sent before is out of date.
        const theirs = documentValues(meta, stored);
        const typed = isEdit;
        isEdit = (field, value) =>
          later.has(field.name)
            ? typed(field, value)
            : wireText(field, value) !== wireText(field, theirs[field.name]);
        const newer = Object.entries(values).filter(([name]) => later.has(name));
        const rest = sendable({ ...theirs, ...Object.fromEntries(newer) }, theirs);
        if (!meta.fields.some((field) => later.has(field.name) && canSend(field))) return null;
        editsAfter.current.set(rest, isEdit);
        setSendingRest(true);
        return rest;
      });
      adoptSaved(saved, currentVersion, isEdit);
      refreshMemberships();
      // Only now: a save that fails leaves a held-back update to warn about.
      setConflict(false);
      // What a field says about the saved settings follows them.
      if (settingsMode) {
        void queryClient.invalidateQueries({ queryKey: settingsKeys.document(entity) });
      } else askForRights();
      if (closed.length > 0) {
        setServerError(savedWithout(closed));
        return null;
      }
      pushToast({ title: t("form.lifecycle.saved"), variant: "success" });
      return saved;
    } catch (caught) {
      if (caught instanceof WentThroughOutOfSight) {
        tellOutOfSight(caught.sent as Record<string, unknown>);
        return null;
      }
      if (caught instanceof ApiError && isInvalidInput(caught)) {
        const stray = applyFieldErrors(meta, caught.fieldErrors, setError, t);
        if (stray.length > 0) setServerError(stray.join(" "));
        else if (caught.fieldErrors.length === 0) setServerError(caught.message);
        return null;
      }
      if (isSuspension(caught)) {
        const found = createdEarlier.current;
        const isOpen = creation.isOpen || (found?.updates ?? updates).isOpen;
        if (isOpen) setRetry({ what: "save", text: t("write.unanswered") });
        return null;
      }
      const again = failureToRepeat(caught, t);
      if (again !== null) {
        setRetry({ what: "save", text: again });
        return null;
      }
      const refused = caught as ApiError;
      if (refused.status === 403 || refused.status === 404) {
        askForRights();
        const created = createdEarlier.current;
        if (created !== null) offerRecord(created, t("write.saved_without_later"));
        else if (earlierSave.isStored) setServerError(t("write.saved_without_later"));
        else setServerError(t("write.forbidden", { reason: refused.detail ?? refused.message }));
        return null;
      }
      if (isAnswerGone(refused)) {
        // The record is there without what was changed afterwards. Until the
        // form is given up its key stays, so that nothing makes a second one.
        const made = recordOf(refused);
        if (made === null) setServerError(refused.message);
        else {
          const path = recordPath(made.entity, made.id);
          setRetry({ what: "open", text: t("write.earlier_changed"), path });
        }
        return null;
      }
      if (refused.status === 409 && refused.fieldErrors.length > 0) {
        const stray = applyFieldErrors(meta, refused.fieldErrors, setError, t);
        if (stray.length > 0) setServerError(stray.join(" "));
        return null;
      }
      const found = createdEarlier.current;
      if (!isVersionConflict(refused)) setServerError(refused.message);
      else if (settingsMode || documentId !== null) setConflict(true);
      else if (found === null) setServerError(refused.message);
      else offerRecord(found, t("write.earlier_changed"));
      return null;
    } finally {
      setSendingRest(false);
    }
  }

  /** `sent` is stored, and its record cannot be opened any more. Nothing else is known. */
  function tellOutOfSight(sent: Record<string, unknown>): void {
    const { isEdit, isLate } = editsSince(sent);
    if (isLate) setServerError(t("write.saved_out_of_sight_later"));
    else {
      pushToast({ title: t("write.saved_out_of_sight"), variant: "success", stays: true });
    }
    if (settingsMode || documentId !== null) {
      // What was sent is no edit any more; the version it made is not known.
      const known = { ...startedFrom.current, ...sent, version: currentVersion };
      adoptSaved(known, currentVersion ?? 0, isEdit);
      lookAgain();
    } else if (!isLate) {
      takeHeldUpdate();
      reset(initial);
    }
  }

  /** The record is loaded again, and with it whether it can still be opened. */
  function lookAgain(): void {
    void queryClient.invalidateQueries({
      queryKey:
        settingsMode || documentId === null
          ? settingsKeys.document(entity)
          : resourceKeys.detail(entity, documentId),
    });
  }

  /**
   * The record was anonymized after a save from this form, whose answer never
   * came (#584). What the form holds may be what was erased, and the record can
   * look as it did before that save, so that the version does not tell. Nothing
   * more is sent until the person has loaded the record anew, or gives up.
   */
  function wasErased(): boolean {
    const found = createdEarlier.current;
    if (found === null) return updates.wasErased;
    return creation.wasErased || found.updates.wasErased;
  }

  /** What a save sends of `values`: nothing of a locked field. */
  function sendable(
    values: Record<string, unknown>,
    before: Record<string, unknown>,
  ): Record<string, unknown> {
    const changes = submitPayload(meta, values, before, writes);
    return Object.fromEntries(Object.entries(changes).filter(([name]) => !lock.fields.has(name)));
  }

  /** {@link sendable}, or `null` when all of it is `known` to be stored already. */
  function changesSince(
    values: Record<string, unknown>,
    known: Record<string, unknown>,
  ): Record<string, unknown> | null {
    const changes = sendable(values, known);
    const isNew = meta.fields.some(
      (field) =>
        field.name in changes &&
        wireText(field, changes[field.name]) !== wireText(field, known[field.name]),
    );
    return isNew ? changes : null;
  }

  function savedWithout(closed: FieldDef[]): string {
    return t("write.saved_without_closed", {
      fields: closed.map((field) => field.label ?? field.name).join(", "),
    });
  }

  /** The new record exists, and the form holds text that is not in it. */
  function offerRecord({ record }: CreatedEarlier, text: string): void {
    setRetry({ what: "open", text, path: recordPath(entity, record.id) });
  }

  /** Whether something in `sent` can no longer be sent as it was: its field is locked by now. */
  function isKeptFrom(sent: Record<string, unknown> | null): boolean {
    const open = new Set(meta.fields.filter(canSend).map((field) => field.name));
    return Object.keys(sent ?? {}).some((name) => !open.has(name));
  }

  /** Remember the form as `payload` is sent: {@link editsSince} compares with it. */
  function noteSent(payload: Record<string, unknown>): IsEdit {
    const isEdit = editsFromNowOn();
    editsAfter.current.set(payload, isEdit);
    return isEdit;
  }

  function editsSince(sent: Record<string, unknown>): { isEdit: IsEdit; isLate: boolean } {
    const isEdit = editsAfter.current.get(sent) ?? (() => false);
    return { isEdit, isLate: fieldsWith(isEdit).length > 0 };
  }

  /**
   * A change is without an answer, and the form has been locked since. What
   * came of it is asked for with the change as it was: without its locked
   * fields it would be another one, and be refused although the first is stored.
   */
  async function settleUpdate(version: number): Promise<Document | null> {
    const { stored, sent } = await updates.settle();
    const { isEdit, isLate } = editsSince(sent);
    adoptSaved(stored, version, isEdit);
    refreshMemberships();
    setConflict(false);
    askForRights();
    if (isLate) {
      setServerError(t("write.saved_without_later"));
      return null;
    }
    pushToast({ title: t("form.lifecycle.saved"), variant: "success" });
    return stored;
  }

  /** {@link saveDocument} for a record that is not stored yet, as far as the form knows. */
  async function saveNew(
    payload: Record<string, unknown>,
    values: Record<string, unknown>,
  ): Promise<Document | null> {
    const earlier = createdEarlier.current;
    const isClosed =
      earlier === null
        ? isKeptFrom(creation.waiting)
        : isKeptFrom(earlier.updates.waiting) ||
          fieldsWith(earlier.isEdit).some((field) => !canSend(field));
    if (isClosed) return await settleCreation();
    const isEdit = noteSent(payload);
    const closed = fieldsWith(isEdit);
    const created = await createOnce(payload, values, isEdit);
    refreshMemberships();
    if (closed.length > 0) {
      offerRecord(
        createdEarlier.current ?? rememberCreated(created, payload),
        savedWithout(closed),
      );
      return null;
    }
    pushToast({ title: t("form.lifecycle.saved"), variant: "success" });
    return created;
  }

  /** {@link settleUpdate} for a new record. */
  async function settleCreation(): Promise<Document | null> {
    let found = createdEarlier.current;
    if (found === null) {
      const { answer, sent } = await creation.settle();
      found = rememberCreated(answer, sent);
    } else if (found.updates.isOpen) {
      const { stored, sent } = await found.updates.settle();
      noteChanged(found, stored, sent);
    }
    if (fieldsWith(found.isEdit).length > 0) {
      offerRecord(found, t("write.saved_without_later"));
      return null;
    }
    pushToast({ title: t("form.lifecycle.saved"), variant: "success" });
    return found.record;
  }

  /** From now on a save changes this record: another one is never made. */
  function rememberCreated(record: Document, sent: Record<string, unknown>): CreatedEarlier {
    refreshMemberships();
    const { isEdit } = editsSince(sent);
    const updates = updatesOf(entity, String(record.id));
    const found = { record, sent, isEdit, updates, told: false };
    createdEarlier.current = found;
    return found;
  }

  function noteChanged(
    found: CreatedEarlier,
    stored: Document,
    sent: Record<string, unknown>,
  ): void {
    refreshMemberships();
    found.record = stored;
    found.sent = { ...found.sent, ...sent };
    found.isEdit = editsSince(sent).isEdit;
  }

  /**
   * Create the record, or bring it up to date if an earlier attempt without
   * an answer turns out to have created it: never a second one.
   */
  async function createOnce(
    payload: Record<string, unknown>,
    values: Record<string, unknown>,
    isEdit: IsEdit,
  ): Promise<Document> {
    let found = createdEarlier.current;
    if (found === null) {
      const { answer: record, earlier } = await creation.run(payload);
      if (earlier === null) return record;
      found = rememberCreated(record, earlier);
    }
    try {
      return await bringUpToDate(found, values, isEdit);
    } catch (caught) {
      // Whoever gives up now should know that there is a record. After a
      // conflict or a refusal the form says so itself; about a suspended
      // company the app does, which knows nothing of the record.
      const saysSo =
        isVersionConflict(caught) ||
        (caught instanceof ApiError && [403, 404].includes(caught.status) && !isSuspension(caught));
      if (!found.told && !saysSo) {
        pushToast({ title: t("write.earlier_done"), variant: "info", stays: true });
        found.told = true;
      }
      throw caught;
    }
  }

  async function bringUpToDate(
    found: CreatedEarlier,
    values: Record<string, unknown>,
    isEdit: IsEdit,
  ): Promise<Document> {
    const known = found.sent;
    // With a change under way nobody knows what is stored: the next one finds out.
    const changes =
      changesSince(values, known) ?? (found.updates.isOpen ? sendable(values, known) : null);
    if (changes === null) return found.record;
    editsAfter.current.set(changes, isEdit);
    const stored = await found.updates.run(changes, Number(found.record.version), (own, sent) => {
      noteChanged(found, own, sent);
      const rest = changesSince(values, found.sent);
      if (rest !== null) editsAfter.current.set(rest, isEdit);
      return rest;
    });
    return stored;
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
        void navigate(recordPath(entity, id), { replace: true });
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
    action: LifecycleAction,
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
        await performAction({
          action,
          content: { version },
          successMessage: t("form.lifecycle.submitted"),
          adopt: true,
          startOver: { kind: "lifecycle", action },
        });
        return;
      }
      if (action === "cancel") {
        const reason = options?.reason?.trim() ?? "";
        const version = isDirty || hasTypedLinks ? await saveEdits() : currentVersion;
        if (version === null) return;
        await performAction({
          action,
          content: { version },
          successMessage: t("form.lifecycle.cancelled"),
          adopt: true,
          startOver: { kind: "lifecycle", action, reason },
          ...(reason === "" ? {} : { afterSuccess: () => postReason(documentId, reason) }),
        });
        return;
      }
      await performAction({
        action,
        content: { version: currentVersion },
        successMessage: t("form.lifecycle.amended"),
        adopt: false,
        startOver: { kind: "lifecycle", action },
        afterSuccess: (saved) => {
          const nextId: unknown = saved.id;
          if (typeof nextId === "string" && nextId !== "") {
            void navigate(recordPath(entity, nextId), { replace: false });
          }
          return Promise.resolve();
        },
      });
    } finally {
      actionInFlight.current = false;
    }
  }

  /** Why a document was cancelled, as a comment. The cancel itself is already through. */
  async function postReason(id: string, reason: string): Promise<void> {
    const comment = new RepeatSafeWrite<string, CommentItem | null>(
      (body, idempotencyKey) => getApi().createComment(entity, id, { body }, { idempotencyKey }),
      () => Promise.resolve(null),
    );
    try {
      await comment.run(reason).catch((caught: unknown) => {
        if (!isOutcomeUnknown(caught)) throw caught;
        return comment.run(reason);
      });
      await queryClient.invalidateQueries({ queryKey: activityKeys.comments(entity, id) });
      await queryClient.invalidateQueries({ queryKey: activityKeys.timeline(entity, id) });
    } catch {
      // Say so instead of toasting success twice.
      pushToast({ title: t("form.lifecycle.reason_failed"), variant: "error" });
    }
  }

  /** For Discard: the edits are given up, so a held-back update may come in. */
  function takeHeldUpdate(): void {
    takeHeld.current = true;
    dropRetry();
    // It was about what is given up here.
    setServerError(null);
    // What is entered next is another record.
    creation.forget();
    createdEarlier.current = null;
    if (updates.wasErased) updates.forget();
  }

  async function onReload(): Promise<void> {
    // The edits go as soon as the answer is here: too late to save them.
    links.stopWaiting();
    setServerError(null);
    setRetry(null);
    const { data } = await reloadDocument();
    // A failed reload keeps the edits and the banner.
    if (data !== undefined) {
      setConflict(false);
      updates.forget();
      adoptSaved(data, data.version as number);
    }
  }

  return {
    form,
    save,
    setError,
    reset,
    isDirty: isDirty || hasTypedLinks,
    isSubmitting: saving,
    // A running save writes the values anyway: nothing to take back yet. One
    // that still waits for a search has sent nothing, and Discard calls it off.
    canDiscard: (isDirty || hasTypedLinks) && !isSubmitting && !sendingRest && !transitioning,
    errors,
    serverError: serverError ?? (isSuspended ? null : (retry?.text ?? null)),
    setServerError,
    failures,
    noteFailure,
    conflict,
    currentVersion,
    transitioning,
    lifecycleStatus,
    announcement,
    tryAgain: retry === null || isSuspended ? null : tryAgain,
    tryAgainLabel: t(retry?.what === "open" ? "write.open_record" : "form.lifecycle.retry"),
    unsettled,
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
    onTransition,
    onLifecycleAction,
    onReload,
    takeHeldUpdate,
    writes,
  };
}

export type { WorkflowTransition };
