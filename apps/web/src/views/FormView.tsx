import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ComponentType, JSX } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Controller, FormProvider, useForm, useFormContext } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, MoreHorizontal, PanelRight } from "lucide-react";
import {
  activityKeys,
  ApiError,
  availableTransitions,
  buildZodSchema,
  canEditInState,
  fieldLabel,
  lockedFieldsForState,
  recordTitle,
  resourceKeys,
  shouldShowField,
  Slot,
  stateStyleTone,
  useI18n,
  useSessionStore,
  useUiStore,
  useWidget,
  type AttachmentItem,
  type Document,
  type EntityMeta,
  type FieldDef,
  type FieldValidationError,
  type LayoutNode,
  type WidgetProps,
  type WorkflowTransition,
} from "@justerp/engine";
import type {
  AttachmentRef,
  AttachmentWidgetExtra,
  DynamicLinkWidgetExtra,
  LinkOption,
  LinkWidgetExtra,
} from "@justerp/ui";
import {
  Button,
  buttonVariants,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  ErrorBoundary,
  AttachmentWidget,
  HideFieldLabels,
  Label,
  LINK_LABEL_TTL_MS,
  Skeleton,
  StatusBadge,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Textarea,
  type StatusTone,
} from "@justerp/ui";
import { clearLinkLabelCache } from "@justerp/ui";
import { getApi } from "../app/api.js";
import {
  useDocument,
  useEntityMeta,
  useEntityView,
  useSettingsDocument,
} from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";
import { CustomizeButton } from "../customization/CustomizeDialog.js";
import { ActivityPanel, readActivityOpen, writeActivityOpen } from "./ActivityPanel.js";
import {
  AmendedFromLink,
  amendedFromOf,
  DocStatusBadge,
  docStatusOf,
  LifecycleButtons,
  newIdempotencyKey,
  type DocLifecycleStatus,
  type LifecycleActionName,
} from "./LifecycleActions.js";
import { reportError } from "../app/reportError.js";
import { ShareDialog } from "../access/ShareDialog.js";
import { useShareRight } from "../access/useAccess.js";

/** Registry widgets accept their search extras on top of base widget props. */
type ExtraWidgetProps = WidgetProps &
  Partial<LinkWidgetExtra> &
  Partial<DynamicLinkWidgetExtra> &
  Partial<AttachmentWidgetExtra>;

/** Surface the server message (notably 403 titles) in the error path. */
function queryErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unknown error";
}

/**
 * Presentational status tone for the header badge. Keyword-based on
 * purpose: there is no tone metadata, so unrecognized values stay neutral.
 */
function toneForStatus(value: string): StatusTone {
  const normalized = value.toLowerCase();
  if (/active|paid|approved|success|complet|shipped/.test(normalized)) return "success";
  if (/pending|lead|new|trial|draft|progress/.test(normalized)) return "info";
  if (/fail|error|overdue|cancel|block|bann/.test(normalized)) return "danger";
  return "neutral";
}

/**
 * Record-level actions behind the form's More menu (issue #92, slice 2).
 * The Share entry appears only when the caller holds the `share` right on
 * the entity (probed once through the shares endpoint; a 403 hides it).
 * New documents and settings forms have no shareable row, so the menu
 * keeps its "no actions" placeholder there.
 */
function RecordActionsMenu({
  entity,
  documentId,
}: {
  entity: string;
  documentId: string | null;
}): JSX.Element {
  const [shareOpen, setShareOpen] = useState(false);
  const shareRight = useShareRight(entity, documentId);
  const canShare = documentId !== null && shareRight.data === true;
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" variant="ghost" size="icon" aria-label="More actions">
            <MoreHorizontal className="size-4" aria-hidden="true" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {canShare ? (
            <DropdownMenuItem onSelect={() => setShareOpen(true)}>Share…</DropdownMenuItem>
          ) : (
            <DropdownMenuItem disabled>No additional actions</DropdownMenuItem>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {canShare && (
        <ShareDialog
          entity={entity}
          documentId={documentId}
          open={shareOpen}
          onOpenChange={setShareOpen}
        />
      )}
    </>
  );
}

export interface FormViewProps {
  entity: string;
  /** Document id, or `null` for a new document. Ignored in settings mode. */
  documentId: string | null;
  /**
   * Settings mode (issue 180): the singleton form loads through
   * `GET /api/v1/settings/{entity}` and saves through `PATCH` with the
   * version. No list to go back to, no New, no delete — the heading is
   * the entity label.
   */
  settings?: boolean;
}

/** Fallback layout: every editable field in one section when no form view exists. */
function synthesizedLayout(meta: EntityMeta): LayoutNode[] {
  return [
    {
      section: { id: "sec_main", label: meta.label },
      children: meta.fields
        .filter((field) => isEditable(field))
        .map((field) => ({ field: { id: `f_${field.name}`, field: field.name } })),
    },
  ];
}

function isEditable(field: FieldDef): boolean {
  return field.read_only !== true && field.type !== "computed";
}

/**
 * Query-param prefill for new documents (issue #56): the calendar's
 * empty-day click links to `/new?{date_field}=YYYY-MM-DD`. Only editable
 * top-level fields apply, and explicit values win over defaults — never
 * over a saved document.
 */
function applyPrefill(
  meta: EntityMeta,
  initial: Record<string, unknown>,
  params: URLSearchParams,
): Record<string, unknown> {
  const next = { ...initial };
  for (const field of meta.fields) {
    if (!isEditable(field)) continue;
    const raw = params.get(field.name);
    if (raw !== null && raw !== "") next[field.name] = raw;
  }
  return next;
}

/** Blank values for a new document, honoring field defaults. */
function blankValues(meta: EntityMeta): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const field of meta.fields) {
    if (!isEditable(field)) continue;
    values[field.name] = field.default ?? null;
  }
  return values;
}

/** Form values from a saved document (missing fields become `null`). */
function documentValues(meta: EntityMeta, doc: Document): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const field of meta.fields) {
    if (!isEditable(field)) continue;
    const value: unknown = doc[field.name];
    values[field.name] = value === undefined ? (field.default ?? null) : value;
  }
  return values;
}

/**
 * Only editable fields travel over the wire; unknown keys never do.
 * Unset fields are omitted, not sent as `null`: the resource API rejects
 * explicit `null` for plain columns on create (400), while PATCH already
 * strips `null`s server-side — so omission behaves identically there.
 *
 * Attachment widgets hold stored references (`AttachmentRef`), but the API
 * speaks id lists: `attachment` fields submit `string[]`, `image` fields
 * one id (or nothing when cleared).
 */
function submitPayload(meta: EntityMeta, values: Record<string, unknown>): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const field of meta.fields) {
    if (!isEditable(field)) continue;
    const value: unknown = values[field.name];
    if (value === null || value === undefined) continue;
    if (field.type === "attachment") {
      const ids = storedIds(value);
      if (ids.length > 0) payload[field.name] = ids;
      continue;
    }
    if (field.type === "image") {
      const ids = storedIds(value);
      if (ids.length > 0) payload[field.name] = ids[0];
      continue;
    }
    payload[field.name] = value;
  }
  return payload;
}

/**
 * Metadata-driven form: the compiled form layout tree (or a synthesized
 * one-section layout) renders through the widget registry, validated by a
 * Zod schema built from the same metadata. No per-entity code.
 */
export function FormView({ entity, documentId, settings = false }: FormViewProps): JSX.Element {
  const metaQuery = useEntityMeta(entity);
  const viewQuery = useEntityView(entity, "form");
  const docQuery = useDocument(entity, settings ? null : documentId);
  // Unconditional so the hook order stays stable: disabled unless the
  // form renders in settings mode.
  const settingsQuery = useSettingsDocument(settings ? entity : "");
  // Live updates arrive as invalidation hints and refetch through the API.
  const settingsDocId =
    settings && typeof settingsQuery.data?.["id"] === "string"
      ? (settingsQuery.data["id"] as string)
      : null;
  useRealtimeInvalidation({
    entities: [entity],
    documentId: settings ? settingsDocId : documentId,
  });
  // Unconditional (hook order): the calendar's empty-day link carries the
  // date as a query param (`/new?{date_field}=YYYY-MM-DD`).
  const [searchParams] = useSearchParams();

  const meta = metaQuery.data?.data;
  const doc = settings ? settingsQuery.data : documentId === null ? undefined : docQuery.data;

  // NB: on query error `data` stays `undefined`, so the error branches must
  // come first — otherwise a 403 hangs on "Loading…" instead of rendering.
  if (metaQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load {entity}.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(metaQuery.error)}</p>
        <Button type="button" variant="outline" onClick={() => void metaQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (settings && settingsQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load {entity} settings.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(settingsQuery.error)}</p>
        <Button type="button" variant="outline" onClick={() => void settingsQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (!settings && documentId !== null && docQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load this record.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(docQuery.error)}</p>
        <Button type="button" variant="outline" onClick={() => void docQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (
    metaQuery.isPending ||
    meta === undefined ||
    viewQuery.isPending ||
    (settings
      ? settingsQuery.isPending || doc === undefined
      : documentId !== null && doc === undefined)
  ) {
    return (
      <Card>
        <CardContent className="flex flex-col gap-2 p-4" role="status">
          <span className="sr-only">Loading…</span>
          <Skeleton className="h-8 w-1/3" />
          <Skeleton className="h-[52px] w-full" />
          <Skeleton className="h-[52px] w-full" />
        </CardContent>
      </Card>
    );
  }

  // A settings route for a non-singleton entity is a wrong address, not
  // an empty form: the settings endpoint would 400, but the explicit
  // message names the actual problem. `undefined` (older backends) is
  // allowed through — the endpoint is the source of truth then.
  if (settings && meta.singleton === false) {
    return (
      <div role="alert">
        <p>{meta.label} is not a settings entity.</p>
      </div>
    );
  }

  const layout = viewQuery.data?.data.layout ?? synthesizedLayout(meta);
  const blank =
    doc === undefined || (!settings && documentId === null)
      ? applyPrefill(meta, blankValues(meta), searchParams)
      : documentValues(meta, doc);
  const initial = blank;
  const version = typeof doc?.["version"] === "number" ? doc["version"] : null;
  // Workflow state for the header badge and transition bar: the stored
  // `workflow_state`, falling back to the flow's initial state for new
  // documents and pre-workflow rows. Unrelated to the `status` select.
  const storedWorkflowState =
    doc !== undefined && typeof doc["workflow_state"] === "string"
      ? (doc["workflow_state"] as string)
      : null;
  const workflowState = storedWorkflowState ?? meta.workflow?.initial_state ?? null;
  const workflowStyle =
    workflowState === null
      ? null
      : (meta.workflow?.states.find((state) => state.name === workflowState)?.style ?? null);
  const title = settings || doc === undefined ? null : recordTitle(meta, doc);
  const rawName = doc?.["name"];
  const docName = settings || typeof rawName !== "string" || rawName === "" ? null : rawName;
  const statusValue = doc !== undefined && typeof doc["status"] === "string" ? doc["status"] : null;
  const statusTone: StatusTone =
    workflowState !== null && meta.workflow !== undefined && meta.workflow !== null
      ? stateStyleTone(workflowStyle)
      : toneForStatus(statusValue ?? "");
  // Document lifecycle (§11, issue 272): engine-managed `docstatus`,
  // the submittable flag from metadata and the amendment marker. New
  // documents and settings forms carry no lifecycle state.
  const docstatus = settings ? null : docStatusOf(doc);
  const amendedFrom = settings ? null : amendedFromOf(doc?.["amended_from"]);
  const isSubmittable = settings ? false : meta.is_submittable === true;

  return (
    <FormBody
      key={`${entity}:${settings ? "settings" : (documentId ?? "new")}:${version ?? 0}`}
      entity={entity}
      meta={meta}
      layout={layout}
      initial={initial}
      title={title}
      docName={docName}
      version={version}
      documentId={settings ? settingsDocId : documentId}
      settingsMode={settings}
      statusValue={workflowState ?? statusValue}
      statusTone={statusTone}
      workflowState={settings ? null : workflowState}
      docstatus={docstatus}
      amendedFrom={amendedFrom}
      isSubmittable={isSubmittable}
      reloadDocument={
        settings
          ? () => settingsQuery.refetch().then((result) => ({ data: result.data }))
          : () => docQuery.refetch()
      }
    />
  );
}

interface FormBodyProps {
  entity: string;
  meta: EntityMeta;
  layout: LayoutNode[];
  initial: Record<string, unknown>;
  /** Record title for an existing document, null for a new one. */
  title: string | null;
  /**
   * Naming-series `name` (e.g. `CUST-00001`) for the header chip; falls
   * back to the UUID when `name` is absent. Null for a new document.
   */
  docName: string | null;
  version: number | null;
  documentId: string | null;
  /**
   * Settings mode (issue 180): save through `PATCH settings` instead of
   * the resource endpoint, and render the settings chrome (entity label
   * heading, no back-to-list link). The activity rail keeps working: the
   * timeline routes serve the singleton's document id.
   */
  settingsMode?: boolean;
  /** Raw `status` value for the header badge, null when absent. */
  statusValue: string | null;
  /** Workflow-aware badge tone (falls back to the keyword tone). */
  statusTone?: StatusTone;
  /** Current workflow state for transitions and locks, null when none. */
  workflowState?: string | null;
  /** Engine-managed lifecycle state (§11), null for new/settings docs. */
  docstatus?: DocLifecycleStatus | null;
  /** Amendment source marker when set (`{ id, name }` or bare name). */
  amendedFrom?: { id?: string; name: string } | null;
  /** True when the entity moves through Draft → Submitted → Cancelled. */
  isSubmittable?: boolean;
  reloadDocument: () => Promise<{ data: Document | undefined }>;
}

/**
 * Workflow field locks for the subtree: fields the current state holds
 * read-only (the server enforces the same set, so this is a hint, not a
 * gate). A context avoids threading props through every layout level.
 */
interface WorkflowLock {
  lockedFields: ReadonlySet<string>;
  lockReason: string | null;
}

const WorkflowLockContext = createContext<WorkflowLock>({
  lockedFields: new Set(),
  lockReason: null,
});

/**
 * Workflow transition bar: one button per transition the caller may take
 * now (state, roles and conditions already filtered). `require_comment`
 * transitions open a small dialog; 409 reuses the conflict banner.
 */
function TransitionBar({
  transitions,
  disabled,
  onRun,
}: {
  transitions: WorkflowTransition[];
  disabled: boolean;
  onRun: (action: string, comment?: string) => void;
}): JSX.Element | null {
  const [pending, setPending] = useState<WorkflowTransition | null>(null);
  const [comment, setComment] = useState("");
  if (transitions.length === 0) return null;
  function start(transition: WorkflowTransition): void {
    if (transition.require_comment === true) {
      setPending(transition);
      setComment("");
      return;
    }
    onRun(transition.name);
  }
  return (
    <>
      <div className="flex flex-wrap items-center gap-2" aria-label="Workflow transitions">
        {transitions.map((transition) => (
          <Button
            key={transition.name}
            type="button"
            variant="outline"
            size="sm"
            disabled={disabled}
            onClick={() => start(transition)}
          >
            {transition.name}
          </Button>
        ))}
      </div>
      <Dialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) setPending(null);
        }}
      >
        <DialogContent aria-label={`Comment for ${pending?.name ?? "transition"}`}>
          <DialogHeader>
            <DialogTitle>{pending?.name}</DialogTitle>
            <DialogDescription>
              This transition needs a comment, stored with the record.
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="workflow-comment">Comment</Label>
            <Textarea
              id="workflow-comment"
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              rows={3}
            />
          </div>
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => setPending(null)}>
              Cancel
            </Button>
            <Button
              type="button"
              disabled={comment.trim() === "" || disabled}
              onClick={() => {
                if (pending !== null) {
                  onRun(pending.name, comment.trim());
                  setPending(null);
                }
              }}
            >
              Confirm
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

/**
 * Map server field errors onto the form. Returns messages for fields that do
 * not exist in the metadata so the caller can surface them as a form error.
 */
function applyFieldErrors(
  meta: EntityMeta,
  fieldErrors: FieldValidationError[],
  setError: (field: string, error: { type: "server"; message: string }) => void,
): string[] {
  const stray: string[] = [];
  for (const item of fieldErrors) {
    if (meta.fields.some((field) => field.name === item.field)) {
      setError(item.field, { type: "server", message: item.message });
    } else {
      stray.push(`${item.field}: ${item.message}`);
    }
  }
  return stray;
}

function FormBody({
  entity,
  meta,
  layout,
  initial,
  title,
  docName,
  version,
  documentId,
  settingsMode = false,
  statusValue,
  statusTone,
  workflowState = null,
  docstatus = null,
  amendedFrom = null,
  isSubmittable = false,
  reloadDocument,
}: FormBodyProps): JSX.Element {
  const navigate = useNavigate();
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  const [serverError, setServerError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [currentVersion, setCurrentVersion] = useState<number | null>(version);
  const [transitioning, setTransitioning] = useState(false);
  // Lifecycle (§11, issue 272): the header badge and action buttons
  // follow the engine-managed `docstatus`; the local copy refreshes on
  // every action so the badge never goes stale between refetches.
  const [lifecycleStatus, setLifecycleStatus] = useState<DocLifecycleStatus | null>(docstatus);
  // Announced through the `aria-live` region after every action.
  const [announcement, setAnnouncement] = useState<string | null>(null);
  // A failed action keeps its idempotency key so the retry replays it.
  const [retryAction, setRetryAction] = useState<(() => Promise<void>) | null>(null);
  // Double clicks never double-submit: the ref guards the race between
  // the first click and the re-render that disables the buttons.
  const actionInFlight = useRef(false);
  // The activity rail shows the document timeline and comment composer
  // (issue 168). The collapsed state persists per user; storage failures
  // fall back to open so the page keeps working without localStorage.
  const userId = useSessionStore((state) => state.userId);
  const roles = useSessionStore((state) => state.roles ?? []);
  const [activityOpen, setActivityOpen] = useState(() => readActivityOpen(userId));
  const showActivity = documentId !== null;
  // Workflow framing (§16): transitions the caller may take now plus the
  // field locks of the current state. The server re-checks everything —
  // this only decides which buttons and locks the form shows.
  const workflow = settingsMode ? null : (meta.workflow ?? null);
  const docForConditions = useMemo(
    () => ({ ...initial, workflow_state: workflowState, docstatus: lifecycleStatus }),
    [initial, workflowState, lifecycleStatus],
  );
  const transitions = useMemo(
    () =>
      workflow === null || documentId === null
        ? []
        : availableTransitions(workflow, workflowState ?? undefined, docForConditions, roles),
    [workflow, documentId, workflowState, docForConditions, roles],
  );
  // Fields the metadata lets change after submit (§11): everything
  // else freezes once the document leaves Draft. Cancelled documents
  // freeze entirely (the server rejects every change but amend).
  const allowOnSubmit = useMemo(
    () =>
      new Set(
        meta.fields.filter((field) => field.allow_on_submit === true).map((field) => field.name),
      ),
    [meta],
  );
  const lock = useMemo<WorkflowLock>(() => {
    const locked = new Set<string>();
    let lockReason: string | null = null;
    if (workflow !== null && documentId !== null) {
      for (const name of lockedFieldsForState(workflow, workflowState ?? undefined)) {
        locked.add(name);
      }
      if (locked.size > 0 && workflowState !== null) {
        lockReason = `Read-only in ${workflowState}.`;
      }
    }
    if (isSubmittable && documentId !== null && lifecycleStatus !== null) {
      if (lifecycleStatus === 1) {
        for (const field of meta.fields) {
          if (field.read_only !== true && allowOnSubmit.has(field.name) !== true) {
            locked.add(field.name);
          }
        }
        const hint = t("form.lifecycle.readonly_submitted_hint");
        lockReason = lockReason === null ? hint : `${lockReason} ${hint}`;
      } else if (lifecycleStatus === 2) {
        for (const field of meta.fields) locked.add(field.name);
        const hint = t("form.lifecycle.readonly_cancelled_hint");
        lockReason = lockReason === null ? hint : `${lockReason} ${hint}`;
      }
    }
    return { lockedFields: locked, lockReason };
  }, [workflow, documentId, workflowState, isSubmittable, lifecycleStatus, meta, allowOnSubmit, t]);
  const stateEditable = useMemo(
    () =>
      (workflow === null ||
        documentId === null ||
        canEditInState(workflow, workflowState ?? undefined, roles)) &&
      (isSubmittable !== true || documentId === null || lifecycleStatus !== 2),
    [workflow, documentId, workflowState, roles, isSubmittable, lifecycleStatus],
  );

  /**
   * Run one document action — lifecycle or workflow transition — with
   * the loaded `version` and one idempotency key per user-confirmed
   * attempt (§11, issue 272). 409 reuses the conflict banner and
   * changes nothing; 400 maps field errors onto the form; a network
   * failure keeps the form state and offers a retry with the SAME key.
   * Success refreshes the document, list, timeline and linked-document
   * caches so the status badge never goes stale.
   */
  async function runDocAction(
    action: string,
    options?: {
      comment?: string;
      idempotencyKey?: string;
      successMessage?: string;
      versionOverride?: number;
    },
  ): Promise<Document | null> {
    const actionVersion = options?.versionOverride ?? currentVersion;
    if (documentId === null || actionVersion === null) return null;
    if (actionInFlight.current) return null;
    actionInFlight.current = true;
    const key = options?.idempotencyKey ?? newIdempotencyKey();
    setTransitioning(true);
    setServerError(null);
    setRetryAction(null);
    try {
      const saved = await getApi().runTransition(
        entity,
        documentId,
        action,
        {
          version: actionVersion,
          ...(options?.comment !== undefined ? { comment: options.comment } : {}),
        },
        { idempotencyKey: key },
      );
      const nextVersion: unknown = saved["version"];
      setCurrentVersion(typeof nextVersion === "number" ? nextVersion : currentVersion);
      const nextStatus = docStatusOf(saved);
      if (nextStatus !== null) setLifecycleStatus(nextStatus);
      reset(documentValues(meta, saved));
      clearLinkLabelCache();
      void queryClient.invalidateQueries({ queryKey: resourceKeys.entity(entity) });
      void queryClient.invalidateQueries({
        queryKey: activityKeys.timeline(entity, documentId),
      });
      void queryClient.invalidateQueries({
        queryKey: activityKeys.comments(entity, documentId),
      });
      const doneMessage =
        options?.successMessage ?? t("form.lifecycle.transition_done", { action });
      pushToast({ title: doneMessage, variant: "success" });
      setAnnouncement(doneMessage);
      await reloadDocument();
      return saved;
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 409) {
        setConflict(true);
        return null;
      }
      if (caught instanceof ApiError && caught.status === 400) {
        const stray = applyFieldErrors(meta, caught.fieldErrors, setError);
        if (stray.length > 0 || caught.fieldErrors.length === 0) {
          setServerError([caught.message, ...stray].join(" "));
        }
        return null;
      }
      if (caught instanceof ApiError && caught.status === 403) {
        setServerError(caught.message);
        return null;
      }
      // Network failure (or 5xx): keep the form state, offer a retry
      // with the same idempotency key so it replays, never duplicates.
      setServerError(t("form.lifecycle.network_failed"));
      const comment = options?.comment;
      const successMessage = options?.successMessage;
      setRetryAction(
        () => () =>
          runDocAction(action, { comment, idempotencyKey: key, successMessage }).then(
            () => undefined,
          ),
      );
      return null;
    } finally {
      actionInFlight.current = false;
      setTransitioning(false);
    }
  }

  async function onTransition(action: string, comment?: string): Promise<void> {
    await runDocAction(action, comment !== undefined ? { comment } : undefined);
  }

  /**
   * Confirmed lifecycle action from `LifecycleButtons`. Submit saves
   * unsaved changes first (one explicit step), cancel posts an optional
   * reason as a comment, amend navigates to the created draft.
   */
  async function onLifecycleAction(
    action: LifecycleActionName,
    options?: { reason?: string },
  ): Promise<void> {
    if (documentId === null || currentVersion === null) {
      setServerError(t("form.lifecycle.no_version"));
      return;
    }
    if (action === "submit") {
      // Save-then-submit: validate and persist first so the submit
      // carries the fresh version; a failed save aborts the submit.
      const savedValues = await new Promise<Record<string, unknown> | null>((resolve) => {
        void handleSubmit(
          (values) => resolve(values),
          () => resolve(null),
        )();
      });
      if (savedValues === null) return;
      let submitVersion = currentVersion;
      if (isDirty) {
        const savedDoc = await onSubmit(savedValues);
        if (savedDoc === null) return;
        const nextVersion: unknown = savedDoc["version"];
        submitVersion = typeof nextVersion === "number" ? nextVersion : currentVersion;
      }
      if (submitVersion === null) {
        setServerError(t("form.lifecycle.no_version"));
        return;
      }
      await runDocAction("submit", {
        successMessage: t("form.lifecycle.submitted"),
        versionOverride: submitVersion,
      });
      return;
    }
    if (action === "cancel") {
      const saved = await runDocAction("cancel", { successMessage: t("form.lifecycle.cancelled") });
      if (saved !== null && options?.reason !== undefined) {
        try {
          await getApi().createComment(entity, documentId, { body: options.reason });
          void queryClient.invalidateQueries({
            queryKey: activityKeys.comments(entity, documentId),
          });
          void queryClient.invalidateQueries({
            queryKey: activityKeys.timeline(entity, documentId),
          });
        } catch {
          // The cancel already succeeded; a failed reason comment only toasts.
          pushToast({ title: t("form.lifecycle.cancelled"), variant: "success" });
        }
      }
      return;
    }
    const amended = await runDocAction("amend", { successMessage: t("form.lifecycle.amended") });
    const nextId: unknown = amended?.["id"];
    if (typeof nextId === "string" && nextId !== "") {
      navigate(`/app/${entity}/${encodeURIComponent(nextId)}`, { replace: false });
    }
  }

  function toggleActivity(): void {
    const next = !activityOpen;
    setActivityOpen(next);
    writeActivityOpen(userId, next);
  }
  const schema = useMemo(() => buildZodSchema(meta), [meta]);

  const form = useForm<Record<string, unknown>>({
    resolver: zodResolver(schema),
    defaultValues: initial,
  });
  const {
    handleSubmit,
    setError,
    reset,
    formState: { isDirty, isSubmitting, errors },
  } = form;
  // Attachment fields resolve stored ids to widget references (§20): the
  // read embeds `files: [ids]`, but the widget renders references with
  // download URLs. Hydration swaps raw ids in place without dirtying the
  // form; when it fails (offline, forbidden) the ids stay and the save
  // mapping still works, so the form never depends on the extra request.
  const [hydrateNonce, setHydrateNonce] = useState(0);
  const hydratedKey = useRef<string | null>(null);
  useEffect(() => {
    if (settingsMode || documentId === null) return;
    const names = meta.fields
      .filter((field) => field.type === "attachment" || field.type === "image")
      .map((field) => field.name);
    if (names.length === 0) return;
    const key = `${entity}:${documentId}:${currentVersion ?? 0}:${hydrateNonce}`;
    if (hydratedKey.current === key) return;
    let cancelled = false;
    void (async () => {
      const current = form.getValues();
      const needs = names.filter((name) => {
        const value: unknown = current[name];
        return Array.isArray(value)
          ? value.some((item) => typeof item === "string")
          : typeof value === "string";
      });
      if (needs.length === 0) {
        hydratedKey.current = key;
        return;
      }
      try {
        const { items } = await getApi().listAttachments(entity, documentId);
        if (cancelled) return;
        const byField = new Map<string, AttachmentItem[]>();
        for (const item of items) {
          if (item.field_name === null) continue;
          const list = byField.get(item.field_name) ?? [];
          list.push(item);
          byField.set(item.field_name, list);
        }
        for (const name of needs) {
          if (cancelled) return;
          const rows = byField.get(name) ?? [];
          const field = meta.fields.find((candidate) => candidate.name === name);
          const latest = rows.length > 0 ? rows[rows.length - 1] : undefined;
          form.setValue(
            name,
            field?.type === "image"
              ? latest !== undefined
                ? attachmentRefFromItem(latest)
                : null
              : rows.map(attachmentRefFromItem),
            { shouldDirty: false, shouldValidate: false },
          );
        }
      } catch {
        // Raw ids stay visible as-is; the submit mapping still resolves them.
      }
      if (!cancelled) hydratedKey.current = key;
    })();
    return () => {
      cancelled = true;
    };
  }, [entity, documentId, currentVersion, hydrateNonce, meta, settingsMode, form]);

  async function onSubmit(values: Record<string, unknown>): Promise<Document | null> {
    setServerError(null);
    setConflict(false);
    // A submitted document only accepts `allow_on_submit` fields: strip
    // everything else client-side so an untouched frozen field can never
    // fail the save (the server enforces the same set).
    const payload =
      isSubmittable && lifecycleStatus === 1
        ? Object.fromEntries(
            Object.entries(submitPayload(meta, values)).filter(([key]) => allowOnSubmit.has(key)),
          )
        : submitPayload(meta, values);
    try {
      if (!settingsMode && documentId === null) {
        const created = await getApi().createDocument(entity, payload);
        pushToast({ title: "Saved", variant: "success" });
        const id: unknown = created["id"];
        if (typeof id === "string" && id !== "") {
          navigate(`/app/${entity}/${encodeURIComponent(id)}`, { replace: true });
        }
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
      const nextVersion: unknown = saved["version"];
      setCurrentVersion(typeof nextVersion === "number" ? nextVersion : currentVersion);
      reset(values);
      // This record's title may have changed: drop cached link labels so
      // triggers pointing at it refetch instead of showing the old name.
      clearLinkLabelCache();
      pushToast({ title: "Saved", variant: "success" });
      return saved;
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 400) {
        const stray = applyFieldErrors(meta, caught.fieldErrors, setError);
        if (stray.length > 0 || caught.fieldErrors.length === 0) {
          setServerError([caught.message, ...stray].join(" "));
        }
        return null;
      }
      if (caught instanceof ApiError && caught.status === 409) {
        // A duplicate carries field errors (details.field); only a version
        // conflict shows the "changed by someone else" banner.
        if (caught.fieldErrors.length > 0) {
          const stray = applyFieldErrors(meta, caught.fieldErrors, setError);
          if (stray.length > 0) {
            setServerError([caught.message, ...stray].join(" "));
          }
          return null;
        }
        setConflict(true);
        return null;
      }
      setServerError(caught instanceof Error ? caught.message : "Save failed.");
      return null;
    }
  }

  async function onReload(): Promise<void> {
    setConflict(false);
    setServerError(null);
    setRetryAction(null);
    // Refetch may resolve with a reference-equal cache snapshot, which would
    // not retrigger the reset effect — reset explicitly from fresh data.
    const { data } = await reloadDocument();
    if (data !== undefined) {
      reset(documentValues(meta, data));
      const nextVersion: unknown = data["version"];
      setCurrentVersion(typeof nextVersion === "number" ? nextVersion : null);
      const nextStatus = docStatusOf(data);
      if (nextStatus !== null) setLifecycleStatus(nextStatus);
      // A reload resets attachment fields to raw ids; rehydrate them.
      setHydrateNonce((nonce) => nonce + 1);
    }
  }

  return (
    <section aria-label={meta.label} className="mx-auto w-full max-w-7xl">
      {/* No fixed height anywhere here: the title row wraps onto multiple
          lines and the actions row wraps underneath when space runs short,
          so a long title can never overlap the first card (320–1920px). */}
      <div className="mb-1 flex flex-col gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {settingsMode ? null : (
            <Link
              to={`/app/${entity}`}
              aria-label={`Back to ${meta.label}`}
              className={buttonVariants({ variant: "ghost", size: "icon" })}
            >
              <ArrowLeft className="size-4" aria-hidden="true" />
            </Link>
          )}
          <h1 className="min-w-0 flex-1 basis-48 break-words text-2xl font-semibold tracking-tight">
            {settingsMode
              ? meta.label
              : documentId === null
                ? `New ${meta.label}`
                : (title ?? meta.label)}
          </h1>
          {documentId !== null && (
            <code className="shrink-0 rounded-sm border border-border bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground">
              {docName ?? documentId}
            </code>
          )}
          {/* Document lifecycle (§11): the engine-managed state badge.
              The workflow state keeps its own badge next to it. */}
          {isSubmittable && lifecycleStatus !== null && <DocStatusBadge status={lifecycleStatus} />}
          {statusValue !== null && (
            <StatusBadge
              tone={statusTone ?? toneForStatus(statusValue ?? "")}
              title={`Status: ${statusValue}`}
            >
              {statusValue}
            </StatusBadge>
          )}
          {isSubmittable && amendedFrom !== null && (
            <AmendedFromLink entity={entity} value={amendedFrom} />
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isDirty && (
            <span
              aria-label="Unsaved changes"
              className="inline-flex items-center gap-1.5 text-sm text-muted-foreground"
            >
              <span aria-hidden="true" className="size-2 rounded-full bg-highlight" />
              Unsaved changes
            </span>
          )}
          <div className="ms-auto flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              disabled={!isDirty}
              onClick={() => reset(initial)}
            >
              Discard
            </Button>
            <Button
              type="button"
              disabled={isSubmitting || !stateEditable || transitioning}
              title={stateEditable ? undefined : `Read-only in ${workflowState ?? "this state"}.`}
              onClick={() => void handleSubmit((values) => void onSubmit(values))()}
            >
              {isSubmitting ? "Saving…" : "Save"}
            </Button>
            {/* Document lifecycle (§11): Submit / Cancel / Amend for
                saved drafts of submittable entities. Workflow
                transitions render next to them with the same confirm
                and error handling. */}
            {isSubmittable && documentId !== null && lifecycleStatus !== null && (
              <LifecycleButtons
                entity={entity}
                docName={docName}
                documentId={documentId}
                docstatus={lifecycleStatus}
                isDirty={isDirty}
                hasValidationErrors={Object.keys(errors).length > 0}
                busy={transitioning || isSubmitting}
                onAction={(action, options) => void onLifecycleAction(action, options)}
              />
            )}
            {transitions.length > 0 && (
              <TransitionBar
                transitions={transitions}
                disabled={transitioning || isSubmitting}
                onRun={(action, comment) => void onTransition(action, comment)}
              />
            )}
            <ErrorBoundary
              name="customize-dialog"
              onError={(error) =>
                reportError(error, {
                  route: window.location.pathname,
                  entity,
                  boundary: "customize-dialog",
                })
              }
            >
              <CustomizeButton entity={entity} entityLabel={meta.label} />
            </ErrorBoundary>
            <RecordActionsMenu entity={entity} documentId={documentId} />
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label={activityOpen ? "Hide activity" : "Show activity"}
              aria-expanded={activityOpen}
              disabled={!showActivity}
              onClick={() => toggleActivity()}
            >
              <PanelRight className="size-4" aria-hidden="true" />
            </Button>
          </div>
        </div>
      </div>
      {conflict && (
        <div
          role="alertdialog"
          aria-label="This record was changed by someone else"
          className="mb-3 rounded-lg border border-destructive bg-card p-4"
        >
          <p className="text-sm font-medium">This record was changed by someone else.</p>
          <p className="text-sm text-muted-foreground">
            Reload to see their changes, then re-apply yours.
          </p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void onReload()}
            className="mt-2"
          >
            Reload
          </Button>
        </div>
      )}
      {serverError !== null && (
        <div
          role="alert"
          className="mb-3 flex flex-wrap items-center gap-2 text-sm text-destructive"
        >
          <p className="min-w-0 flex-1 basis-48">{serverError}</p>
          {retryAction !== null && (
            <Button type="button" variant="outline" size="sm" onClick={() => void retryAction()}>
              {t("form.lifecycle.retry")}
            </Button>
          )}
        </div>
      )}
      {/* Action results are announced to assistive tech (issue 272). */}
      <p aria-live="polite" role="status" data-testid="lifecycle-announcement" className="sr-only">
        {announcement}
      </p>
      {/* Single mount: stacks below the form on narrow screens, sits beside
          it on wide ones. A duplicate mount would double the landmarks for
          assistive tech, so the layout switches with flex direction. */}
      <div className="flex flex-col items-stretch gap-4 lg:flex-row lg:items-start lg:gap-6">
        <div className="min-w-0 flex-1">
          <FormProvider {...form}>
            <form
              onSubmit={(event) => void handleSubmit((values) => onSubmit(values))(event)}
              className="flex flex-col gap-4"
              noValidate
            >
              <WorkflowLockContext.Provider value={lock}>
                <FormNodes
                  entity={entity}
                  meta={meta}
                  nodes={layout}
                  saving={isSubmitting}
                  form={form}
                  documentId={settingsMode ? null : documentId}
                />
              </WorkflowLockContext.Provider>
              {/* Plain (non-field) attachments (§20): the entity opts in
                  with `attachments: true`, and the section lists every
                  file on the document — field-bound or not. */}
              {!settingsMode && documentId !== null && meta.has_attachments === true ? (
                <DocumentAttachments entity={entity} documentId={documentId} />
              ) : null}
            </form>
          </FormProvider>
        </div>
        {activityOpen && showActivity && documentId !== null && (
          <aside
            aria-label="Activity"
            data-testid="activity-panel"
            className="w-full shrink-0 lg:w-80 xl:w-[320px]"
          >
            <Card>
              <CardHeader>
                <CardTitle className="text-[15px]">Activity</CardTitle>
              </CardHeader>
              <CardContent>
                {/* A malformed timeline response must blank the panel,
                    never the form (issue 183): the boundary keeps every
                    field editable and the form saveable. */}
                <ErrorBoundary
                  name="activity-panel"
                  onError={(error) =>
                    reportError(error, {
                      route: window.location.pathname,
                      entity,
                      boundary: "activity-panel",
                    })
                  }
                >
                  <ActivityPanel entity={entity} documentId={documentId} />
                </ErrorBoundary>
              </CardContent>
            </Card>
          </aside>
        )}
      </div>
      {/* Module panels (e.g. the webhook delivery log on
          webhooks.WebhookSubscription): nothing renders unless an
          enabled module contributes to `{entity}.form.footer`. */}
      {documentId !== null && (
        <ErrorBoundary
          name="form-footer"
          onError={(error) =>
            reportError(error, {
              route: window.location.pathname,
              entity,
              boundary: "form-footer",
            })
          }
        >
          <Slot name={`${entity}.form.footer`} entity={entity} documentId={documentId} />
        </ErrorBoundary>
      )}
    </section>
  );
}

type FormHandle = ReturnType<typeof useForm<Record<string, unknown>>>;

interface FormNodesProps {
  entity: string;
  meta: EntityMeta;
  nodes: LayoutNode[];
  saving: boolean;
  form: FormHandle;
  /** Owning document, or `null` on a new form (uploads stay pending). */
  documentId: string | null;
}

/** A tenant `view_patch` hid this element (`hidden: true` is reversible, #41). */
function isHiddenNode(node: LayoutNode): boolean {
  if ("tab" in node) return node.tab.hidden === true;
  if ("section" in node) return node.section.hidden === true;
  if ("field" in node) return node.field.hidden === true;
  if ("table" in node) return node.table.hidden === true;
  if ("column" in node) return node.column.hidden === true;
  return false;
}

function FormNodes({ entity, meta, nodes, saving, form, documentId }: FormNodesProps): JSX.Element {
  return (
    <>
      {nodes
        .filter((node) => !isHiddenNode(node))
        .map((node, index) => (
          // eslint-disable-next-line react/no-array-index-key
          <LayoutNodeView
            key={nodeKey(node, index)}
            entity={entity}
            meta={meta}
            node={node}
            saving={saving}
            form={form}
            documentId={documentId}
          />
        ))}
    </>
  );
}

function nodeKey(node: LayoutNode, index: number): string {
  if ("tab" in node) return `tab:${node.tab.id}`;
  if ("section" in node) return `section:${node.section.id}`;
  if ("field" in node) return `field:${node.field.id}`;
  if ("table" in node) return `table:${node.table.id}`;
  if ("column" in node) return `column:${node.column.id}:${index}`;
  if ("kanban" in node) return `kanban:${node.kanban.id}`;
  return `calendar:${node.calendar.id}`;
}

interface LayoutNodeViewProps {
  entity: string;
  meta: EntityMeta;
  node: LayoutNode;
  saving: boolean;
  form: FormHandle;
  /** Owning document, or `null` on a new form (uploads stay pending). */
  documentId: string | null;
}

function LayoutNodeView({
  entity,
  meta,
  node,
  saving,
  form,
  documentId,
}: LayoutNodeViewProps): JSX.Element | null {
  if ("tab" in node) {
    return (
      <TabSet
        entity={entity}
        meta={meta}
        node={node}
        saving={saving}
        form={form}
        documentId={documentId}
      />
    );
  }
  if ("section" in node) {
    return (
      <SectionView
        entity={entity}
        meta={meta}
        node={node}
        saving={saving}
        form={form}
        documentId={documentId}
      />
    );
  }
  if ("field" in node) {
    const def = meta.fields.find((field) => field.name === node.field.field);
    if (def === undefined) return null;
    // A tenant layout rename (`set_props { label }`, #41) wins over the
    // field definition, like the list renderer already does for columns.
    const labelled = node.field.label !== undefined ? { ...def, label: node.field.label } : def;
    return <FieldControl entity={entity} def={labelled} saving={saving} documentId={documentId} />;
  }
  return null;
}

interface TabSetProps {
  entity: string;
  meta: EntityMeta;
  node: Extract<LayoutNode, { tab: unknown }>;
  saving: boolean;
  form: FormHandle;
  /** Owning document, or `null` on a new form (uploads stay pending). */
  documentId: string | null;
}

function TabSet({ entity, meta, node, saving, form, documentId }: TabSetProps): JSX.Element {
  const tabs = (node.children ?? []).filter(
    (child): child is Extract<LayoutNode, { tab: unknown }> => "tab" in child,
  );
  const [active, setActive] = useState(tabs[0]?.tab.id ?? "");
  if (tabs.length === 0) {
    return (
      <FormNodes
        entity={entity}
        meta={meta}
        nodes={node.children ?? []}
        saving={saving}
        form={form}
        documentId={documentId}
      />
    );
  }
  const current = tabs.find((tab) => tab.tab.id === active) ?? tabs[0];
  return (
    <Tabs value={current?.tab.id ?? ""} onValueChange={setActive}>
      <TabsList aria-label={node.tab.label ?? "Tabs"}>
        {tabs.map((tab) => (
          <TabsTrigger key={tab.tab.id} value={tab.tab.id}>
            {tab.tab.label ?? tab.tab.id}
          </TabsTrigger>
        ))}
      </TabsList>
      {current !== undefined && (
        <TabsContent value={current.tab.id} className="mt-4">
          <FormNodes
            entity={entity}
            meta={meta}
            nodes={current.children ?? []}
            saving={saving}
            form={form}
            documentId={documentId}
          />
        </TabsContent>
      )}
    </Tabs>
  );
}

interface SectionViewProps {
  entity: string;
  meta: EntityMeta;
  node: Extract<LayoutNode, { section: unknown }>;
  saving: boolean;
  form: FormHandle;
  /** Owning document, or `null` on a new form (uploads stay pending). */
  documentId: string | null;
}

/**
 * True when the section holds exactly one field whose label repeats the
 * section title ("Notes" / "Notes"): the field label is then redundant
 * for sighted users and renders visually hidden (still announced).
 */
function isRedundantLabel(meta: EntityMeta, node: SectionViewProps["node"]): boolean {
  const title = node.section.label?.trim().toLowerCase();
  if (title === undefined || title === "") return false;
  const children = node.children ?? [];
  const only = children.length === 1 ? children[0] : undefined;
  if (only === undefined || !("field" in only)) return false;
  const def = meta.fields.find((field) => field.name === only.field.field);
  if (def === undefined) return false;
  return fieldLabel(def).trim().toLowerCase() === title;
}

function SectionView({
  entity,
  meta,
  node,
  saving,
  form,
  documentId,
}: SectionViewProps): JSX.Element {
  const hideLabel = isRedundantLabel(meta, node);
  const fields = (
    <FormNodes
      entity={entity}
      meta={meta}
      nodes={node.children ?? []}
      saving={saving}
      form={form}
      documentId={documentId}
    />
  );
  return (
    <Card aria-label={node.section.label ?? node.section.id}>
      {node.section.label !== undefined && (
        <CardHeader className="border-b border-border pb-3">
          <CardTitle className="text-[15px]">{node.section.label}</CardTitle>
        </CardHeader>
      )}
      <CardContent className="pt-4">
        <div className="grid gap-x-4 gap-y-6 sm:grid-cols-[repeat(auto-fit,minmax(240px,1fr))]">
          {hideLabel ? <HideFieldLabels>{fields}</HideFieldLabels> : fields}
        </div>
      </CardContent>
    </Card>
  );
}

interface FieldControlProps {
  entity: string;
  def: FieldDef;
  saving: boolean;
  /** Owning document, or `null` on a new form (uploads stay pending). */
  documentId: string | null;
}

function FieldControl({ entity, def, saving, documentId }: FieldControlProps): JSX.Element | null {
  const boundary = `field:${def.name}`;
  return (
    // One failing field widget degrades to an inline alert — the other
    // fields stay editable and the form stays saveable. The inner
    // component owns the throw (including the dev-only `?throwWidget`
    // injection), so the boundary above is always mounted to catch it.
    <ErrorBoundary
      name={boundary}
      resetKeys={[entity, def.name]}
      onError={(error) => reportError(error, { route: window.location.pathname, entity, boundary })}
      fallback={({ reset }) => (
        <div role="alert" className="flex flex-col items-start gap-1 text-sm">
          <p className="text-muted-foreground">Could not show this field.</p>
          <Button type="button" variant="outline" size="sm" onClick={reset}>
            Retry
          </Button>
        </div>
      )}
    >
      <FieldControlInner entity={entity} def={def} saving={saving} documentId={documentId} />
    </ErrorBoundary>
  );
}

function FieldControlInner({
  entity,
  def,
  saving,
  documentId,
}: FieldControlProps): JSX.Element | null {
  const { control, watch, setValue } = useFormContext<Record<string, unknown>>();
  const { lockedFields, lockReason } = useContext(WorkflowLockContext);
  const locked = lockedFields.has(def.name);
  const Widget = useWidget(entity, def.name, def.type);
  const targetMetaCache = useRef(new Map<string, EntityMeta>());
  const linkLabelCache = useRef(new Map<string, { label: string | null; at: number }>());
  const values = watch();
  const today = useMemo(() => new Date().toISOString().slice(0, 10), []);
  if (!shouldShowField(def.depends_on ?? null, values, { user: null, today })) return null;
  if (Widget === undefined) {
    return (
      <p role="note" className="text-sm text-muted-foreground">
        Unsupported field type “{def.type}” for {def.label ?? def.name}.
      </p>
    );
  }
  const Resolved: ComponentType<ExtraWidgetProps> = Widget;
  const siblingField = def.type === "dynamic_link" ? dynamicSiblingField(def) : null;
  // Workflow state lock (§16): the server enforces the same set, so the
  // caption only explains why the control is read-only.
  const lockNote =
    locked && lockReason !== null ? (
      <p className="text-xs text-muted-foreground">{lockReason}</p>
    ) : null;
  // Test-only failure injection (issue 183): honoured in dev builds only,
  // so Playwright can prove one broken widget leaves the form usable.
  // Production builds ignore the parameter (`import.meta.env.DEV` gates it).
  if (
    import.meta.env.DEV &&
    typeof window !== "undefined" &&
    new URLSearchParams(window.location.search).get("throwWidget") === def.name
  ) {
    throw new Error(`Forced widget failure for field "${def.name}" (?throwWidget, dev only).`);
  }
  return (
    <Controller
      name={def.name}
      control={control}
      render={({ field, fieldState }) => {
        if (siblingField !== null) {
          return (
            <>
              <Resolved
                def={def}
                value={dynamicValue(field.value, values[siblingField])}
                onChange={(next) => writeDynamicValue(next, field.onChange, siblingField, setValue)}
                readOnly={def.read_only || locked}
                disabled={saving}
                error={fieldState.error?.message}
                {...linkExtras(def, targetMetaCache.current, linkLabelCache.current)}
              />
              {lockNote}
            </>
          );
        }
        return (
          <>
            <Resolved
              def={def}
              value={field.value ?? null}
              onChange={(next) => {
                // Only stored-file removal confirms: every other field type
                // writes straight through (jsdom has no `confirm`, and a
                // text keystroke must never open a dialog).
                if (def.type !== "attachment" && def.type !== "image") {
                  field.onChange(next);
                  return;
                }
                const confirmed = confirmStoredRemoval(field.value, next, def.label ?? def.name);
                if (confirmed !== undefined) field.onChange(confirmed);
              }}
              readOnly={def.read_only || locked}
              disabled={saving}
              error={fieldState.error?.message}
              {...linkExtras(def, targetMetaCache.current, linkLabelCache.current)}
              {...attachmentExtras(def, entity, documentId)}
            />
            {lockNote}
          </>
        );
      }}
    />
  );
}

function linkTarget(def: FieldDef): string | null {
  if (def.target !== undefined && def.target !== null && def.target !== "") return def.target;
  const raw: unknown = def.options?.target;
  return typeof raw === "string" && raw !== "" ? raw : null;
}

function targetList(def: FieldDef): string[] {
  const raw: unknown = def.options?.targets;
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is string => typeof item === "string");
}

async function cachedTargetMeta(
  cache: Map<string, EntityMeta>,
  target: string,
  signal: AbortSignal,
): Promise<EntityMeta> {
  const hit = cache.get(target);
  if (hit !== undefined) return hit;
  const result = await getApi().getMeta(target, { signal });
  cache.set(target, result.data);
  return result.data;
}

/** Display title for one search hit: the target title field, else `name`, else the id. */
function toLinkOption(
  item: Record<string, unknown>,
  titleField: string | null | undefined,
): LinkOption {
  const id = String(item["id"] ?? "");
  const name = typeof item["name"] === "string" ? item["name"] : null;
  const title = titleField !== undefined && titleField !== null ? item[titleField] : undefined;
  return {
    id,
    label: typeof title === "string" && title !== "" ? title : (name ?? id),
    ...(name !== null ? { name } : {}),
  };
}

async function searchTarget(
  target: string,
  metaCache: Map<string, EntityMeta>,
  query: string,
  signal: AbortSignal,
): Promise<LinkOption[]> {
  const targetMeta = await cachedTargetMeta(metaCache, target, signal);
  const titleField = targetMeta.title_field ?? targetMeta.search_fields?.[0];
  const result = await getApi().searchLinks(target, query, { signal });
  return result.items.map((item) => toLinkOption(item, titleField));
}

/**
 * Title of a stored link id for the combobox trigger, resolved with a plain
 * get and shared across fields so one form fires one request per id.
 * Records the caller cannot read resolve to `null` (raw id stays visible)
 * instead of failing the form. Entries carry the same 60-second TTL as the
 * widget cache so a mounted form picks up renames and tenant switches.
 */
async function loadLinkLabel(
  target: string,
  metaCache: Map<string, EntityMeta>,
  labelCache: Map<string, { label: string | null; at: number }>,
  id: string,
  signal: AbortSignal,
): Promise<string | null> {
  const hit = labelCache.get(id);
  if (hit !== undefined) {
    if (Date.now() - hit.at < LINK_LABEL_TTL_MS) return hit.label;
    labelCache.delete(id);
  }
  const now = Date.now();
  try {
    const targetMeta = await cachedTargetMeta(metaCache, target, signal);
    const doc = await getApi().getDocument(target, id, { signal });
    const title = recordTitle(targetMeta, doc) ?? id;
    labelCache.set(id, { label: title, at: now });
    return title;
  } catch {
    labelCache.set(id, { label: null, at: now });
    return null;
  }
}

/**
 * Sibling column holding a `dynamic_link` field's entity key (§7.2).
 * Mirrors the backend's `entity_field` / `doctype_field` option lookup.
 */
function dynamicSiblingField(def: FieldDef): string | null {
  for (const key of ["entity_field", "doctype_field"]) {
    const raw: unknown = def.options?.[key];
    if (typeof raw === "string" && raw !== "") return raw;
  }
  return null;
}

/** Compose the widget value from the UUID column plus the sibling entity key. */
function dynamicValue(uuid: unknown, entityKey: unknown): { target: string; id: string } {
  return {
    target: typeof entityKey === "string" ? entityKey : "",
    id: typeof uuid === "string" ? uuid : "",
  };
}

/**
 * Split the widget value back into the UUID column and the sibling
 * entity-key column. Clearing the document keeps the entity switcher where
 * it is; picking an entity clears the document (ids are per-entity).
 */
function writeDynamicValue(
  next: unknown,
  writeUuid: (value: string | null) => void,
  siblingField: string,
  setSibling: (field: string, value: unknown, options?: { shouldDirty: boolean }) => void,
): void {
  if (typeof next !== "object" || next === null) {
    writeUuid(null);
    return;
  }
  const record = next as Record<string, unknown>;
  const target = typeof record["target"] === "string" ? record["target"] : "";
  const id = typeof record["id"] === "string" ? record["id"] : "";
  writeUuid(id === "" ? null : id);
  setSibling(siblingField, target, { shouldDirty: true });
}

/** Search callbacks for link fields; other types get no extras. */
function linkExtras(
  def: FieldDef,
  metaCache: Map<string, EntityMeta>,
  labelCache: Map<string, { label: string | null; at: number }>,
): Partial<LinkWidgetExtra> & Partial<DynamicLinkWidgetExtra> {
  if (def.type === "link") {
    const target = linkTarget(def);
    if (target === null) return {};
    return {
      onSearch: (query: string, signal: AbortSignal) =>
        searchTarget(target, metaCache, query, signal),
      loadLabel: (id: string, signal: AbortSignal) =>
        loadLinkLabel(target, metaCache, labelCache, id, signal),
    };
  }
  if (def.type === "dynamic_link") {
    const targets = targetList(def);
    if (targets.length === 0) return {};
    return {
      targets: targets.map((key) => ({ key, label: key })),
      onSearchTarget: (target: string, query: string, signal: AbortSignal) =>
        searchTarget(target, metaCache, query, signal),
      loadLabelTarget: (target: string, id: string, signal: AbortSignal) =>
        loadLinkLabel(target, metaCache, labelCache, id, signal),
    };
  }
  return {};
}

/**
 * The upload target comes from our own API as a presigned storage URL;
 * only `http(s)` targets are fetched so a compromised response cannot
 * turn the browser into a request relay (§20).
 */
function attachmentUploadUrl(raw: string): string {
  const target = new URL(raw);
  if (target.protocol !== "http:" && target.protocol !== "https:") {
    throw new Error("Upload failed (bad URL).");
  }
  return target.toString();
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

/**
 * Confirm before an already-stored file leaves the value. Returns the
 * value to write, or `undefined` when the user cancels (the controlled
 * widget then keeps showing the file). Local-only picks have no id yet
 * and go through untouched.
 */
function confirmStoredRemoval(
  previous: unknown,
  next: unknown,
  label: string,
): unknown | undefined {
  const before = new Set(storedIds(previous));
  const after = new Set(storedIds(next));
  const removed = [...before].filter((id) => !after.has(id));
  if (removed.length === 0) return next;
  const files = removed.length === 1 ? "1 file" : `${removed.length} files`;
  if (!window.confirm(`Remove ${files} from ${label}? The file is deleted when you save.`)) {
    return undefined;
  }
  return next;
}

/** Widget reference for one listed attachment (fresh download URL). */
function attachmentRefFromItem(item: AttachmentItem): AttachmentRef {
  return {
    id: item.id,
    name: item.filename,
    url: item.download_url,
    size: item.size,
    type: item.content_type,
    ...(item.attached_at !== null ? { attachedAt: item.attached_at } : {}),
  };
}

/**
 * Upload one file straight to storage and return its reference (§20): the
 * API mints a presigned PUT, the browser PUTs the bytes, finalize
 * verifies them, and a fresh GET supplies the download URL. The PUT must
 * send the declared content type — the presigned URL signs it.
 */
async function uploadAttachmentFile(
  entity: string,
  documentId: string | null,
  fieldName: string | null,
  file: File,
  signal: AbortSignal,
): Promise<AttachmentRef> {
  const contentType = file.type !== "" ? file.type : "application/octet-stream";
  const started = await getApi().requestAttachmentUpload(entity, documentId, {
    filename: file.name,
    size: file.size,
    content_type: contentType,
    ...(fieldName !== null ? { field_name: fieldName } : {}),
  });
  const put = await fetch(attachmentUploadUrl(started.upload_url), {
    method: "PUT",
    headers: { "Content-Type": contentType },
    body: file,
    signal,
  });
  if (!put.ok) throw new Error(`Upload failed (${put.status}).`);
  const done = await getApi().finalizeAttachmentUpload(entity, started.id, {});
  const full = await getApi().getAttachment(entity, done.id);
  return attachmentRefFromItem(full);
}

/**
 * `onUpload` for `attachment`/`image` fields, mirroring `linkExtras`: the
 * widget stays presentational while the form owns the storage round trip.
 * `documentId` is `null` on a new form — the upload stays pending and the
 * create claims its id.
 */
function attachmentExtras(
  def: FieldDef,
  entity: string,
  documentId: string | null,
): Partial<AttachmentWidgetExtra> {
  if (def.type !== "attachment" && def.type !== "image") return {};
  return {
    onUpload: (file: File, signal: AbortSignal) =>
      uploadAttachmentFile(entity, documentId, def.name, file, signal),
  };
}

/**
 * Plain (non-field) attachments for one document (`ARCHITECTURE.md` §20).
 * Lists every file — field-bound or not — with upload, download and
 * delete. Removing a stored file confirms first and deletes immediately
 * (there is no draft value to drop, unlike field widgets); uploads and
 * deletions reload the list so every URL stays fresh.
 */
function DocumentAttachments({
  entity,
  documentId,
}: {
  entity: string;
  documentId: string;
}): JSX.Element {
  const [refs, setRefs] = useState<AttachmentRef[]>([]);
  const [loadError, setLoadError] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let cancelled = false;
    setLoadError(false);
    getApi()
      .listAttachments(entity, documentId)
      .then(
        ({ items }) => {
          if (!cancelled) setRefs(items.map(attachmentRefFromItem));
        },
        () => {
          if (!cancelled) setLoadError(true);
        },
      );
    return () => {
      cancelled = true;
    };
  }, [entity, documentId]);

  async function handleChange(next: unknown): Promise<void> {
    const incoming = Array.isArray(next) ? (next as AttachmentRef[]) : [];
    const after = new Set(storedIds(incoming));
    const removed = refs.filter((ref) => ref.id !== undefined && !after.has(ref.id));
    if (removed.length === 0) {
      setRefs(incoming);
      return;
    }
    const files = removed.length === 1 ? "1 file" : `${removed.length} files`;
    if (!window.confirm(`Delete ${files}? This removes the file immediately.`)) return;
    setBusy(true);
    try {
      await Promise.all(removed.map((ref) => getApi().deleteAttachment(entity, ref.id as string)));
      const { items } = await getApi().listAttachments(entity, documentId);
      setRefs(items.map(attachmentRefFromItem));
    } catch {
      setLoadError(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card aria-label="Attachments">
      <CardHeader className="border-b border-border pb-3">
        <CardTitle className="text-[15px]">Attachments</CardTitle>
      </CardHeader>
      <CardContent className="pt-4">
        {loadError ? (
          <p role="alert" className="mb-2 text-sm text-destructive">
            Attachments are unavailable right now. Your files are safe — try reloading.
          </p>
        ) : null}
        <AttachmentWidget
          def={{ name: "attachments", type: "attachment", label: "Attachments" }}
          value={refs}
          onChange={(next) => void handleChange(next)}
          onUpload={(file: File, signal: AbortSignal) =>
            uploadAttachmentFile(entity, documentId, null, file, signal)
          }
          disabled={busy}
        />
      </CardContent>
    </Card>
  );
}
