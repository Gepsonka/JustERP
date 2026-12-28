import {
  ApiError,
  choiceLabel,
  fieldLabel,
  isOutcomeUnknown,
  recordTitle,
  shouldShowField,
  startOfLocalDay,
  Slot,
  placeInWorkflow,
  stateStyleTone,
  useI18n,
  useWidget,
  useUnsavedChanges,
  withReadOnlyFields,
  workflowStateField,
  type AttachmentItem,
  type Document,
  type DocumentRights,
  type EntityMeta,
  type FieldDef,
  type LayoutNode,
  type WidgetProps,
  type WorkflowTransition,
  initialValue,
  isEditable,
} from "@justerp/engine";
import {
  type AttachmentRef,
  type AttachmentWidgetExtra,
  type DynamicLinkWidgetExtra,
  type LinkWidgetExtra,
  Button,
  buttonVariants,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  cn,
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
  linkProblem,
  PendingLinks,
  PendingLinksScope,
  fieldOf,
  usePendingLinks,
  Skeleton,
  StatusBadge,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Textarea,
  useIsCompact,
  type RowErrors,
  type StatusTone,
  type TableWidgetExtra,
} from "@justerp/ui";
import { ArrowLeft, GitBranch, MoreHorizontal, PanelRight } from "lucide-react";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ComponentType,
  type JSX,
} from "react";
import {
  Controller,
  FormProvider,
  useFormContext,
  useFormState,
  useWatch,
  type UseFormReturn,
} from "react-hook-form";
import { Link, useSearchParams } from "react-router-dom";
import { ShareDialog } from "../access/ShareDialog.js";
import { useShareRight } from "../access/useAccess.js";
import { getApi } from "../app/api.js";
import { reportError } from "../app/reportError.js";
import { CustomizeButton } from "../customization/CustomizeDialog.js";
import {
  useDocument,
  useDocumentRights,
  useEntityMeta,
  useEntityView,
  useSettingsDocument,
} from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";
import { ActivityPanel, readActivityOpen, writeActivityOpen } from "./ActivityPanel.js";
import { documentTotals, headlineTotal, shownFields } from "./documentTotals.js";
import { FormActionBar } from "./FormActionBar.js";
import { keepMovedFocus } from "./keepMovedFocus.js";
import { DocStatusBadge, LifecycleButtons } from "./LifecycleActions.js";
import { useLinkExtras } from "./linkExtras.js";
import { ModuleWrites } from "./moduleWrites.js";
import {
  docStatusOf,
  documentValues,
  useDocumentActions,
  type DocLifecycleStatus,
} from "./useDocumentActions.js";
import { errorMessages, useRevealProblem } from "./useRevealProblem.js";

/** Registry widgets accept their search extras on top of base widget props. */
type ExtraWidgetProps = WidgetProps &
  Partial<LinkWidgetExtra> &
  Partial<DynamicLinkWidgetExtra> &
  Partial<AttachmentWidgetExtra> &
  TableWidgetExtra;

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

/** Untranslated names of the document states, as status fields spell them. */
const DOC_STATUS_NAMES = ["Draft", "Submitted", "Cancelled"] as const;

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
    if (raw === null || raw === "") continue;
    // The calendar names the day, and means it where the person is.
    next[field.name] = field.type === "datetime" ? (startOfLocalDay(raw) ?? raw) : raw;
  }
  return next;
}

/**
 * What a new document starts with. Every field has a value: without one the
 * form would count as changed as soon as the field appears.
 */
function blankValues(meta: EntityMeta): Record<string, unknown> {
  return Object.fromEntries(meta.fields.map((field) => [field.name, initialValue(field)]));
}

/** The server's answer, or `null` for none and for one that does not say it. */
function readRights(answer: DocumentRights | undefined): DocumentRights | null {
  return typeof answer?.write === "boolean" ? answer : null;
}

/** Whether the user may fill in a new record, or the settings: the roles alone decide. */
function mayFillIn(meta: EntityMeta, ownMeta: EntityMeta, settings: boolean): boolean {
  if (settings) return meta.caller_rights?.write ?? true;
  // With the right to create, but to none of its fields, there is nothing to do here.
  const nothingToFillIn = meta.fields.some(isEditable) && !ownMeta.fields.some(isEditable);
  return (meta.caller_rights?.create ?? true) && !nothingToFillIn;
}

/** When to say that an answer is late. */
const OVERDUE_MS = 1_000;

function useIsOverdue(waiting: boolean): boolean {
  const [overdue, setOverdue] = useState(false);
  useEffect(() => {
    if (!waiting) return;
    const timer = setTimeout(() => setOverdue(true), OVERDUE_MS);
    return () => {
      clearTimeout(timer);
      setOverdue(false);
    };
  }, [waiting]);
  return overdue;
}

/** What to say when the server refuses the record or its metadata. */
interface Refusal {
  title: string;
  detail: string;
}

/**
 * Forbidden or not found. Anything else can pass: the network, a 5xx, too many
 * requests, and an ended session, which the session handling takes care of.
 */
function isRefusal(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 403 || error.status === 404);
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
  const rightsQuery = useDocumentRights(entity, settings ? null : documentId);
  // Unconditional so the hook order stays stable: disabled unless the
  // form renders in settings mode.
  const settingsQuery = useSettingsDocument(settings ? entity : "");
  // Live updates arrive as invalidation hints and refetch through the API.
  const settingsDocId =
    settings && typeof settingsQuery.data?.id === "string" ? settingsQuery.data.id : null;
  useRealtimeInvalidation({
    entities: [entity],
    documentId: settings ? settingsDocId : documentId,
  });
  // Unconditional (hook order): the calendar's empty-day link carries the
  // date as a query param (`/new?{date_field}=YYYY-MM-DD`).
  const [searchParams] = useSearchParams();

  const meta = metaQuery.data?.data;
  const rights = readRights(rightsQuery.data);
  const isSaved = !settings && documentId !== null;
  const readOnlyFields = isSaved ? rights?.read_only_fields : meta?.caller_read_only_fields;
  const ownMeta = useMemo(
    () => (meta === undefined ? undefined : withReadOnlyFields(meta, readOnlyFields ?? [])),
    [meta, readOnlyFields],
  );
  const doc = settings ? settingsQuery.data : documentId === null ? undefined : docQuery.data;

  // NB: on query error `data` stays `undefined`, so the error branches must
  // come first — otherwise a 403 hangs on "Loading…" instead of rendering.
  // A failed refetch keeps the form and the edits in it.
  if (metaQuery.isError && metaQuery.data === undefined) {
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
  if (settings && settingsQuery.isError && settingsQuery.data === undefined) {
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
  // A failed refetch keeps the form, unless the server says the record or the
  // right to it is gone. A new document has none: its disabled query shares
  // the cache entry, and so the errors, of the list.
  const recordError = settings ? settingsQuery.error : documentId === null ? null : docQuery.error;
  const refused = isRefusal(metaQuery.error)
    ? { title: `Could not load ${entity}.`, detail: queryErrorMessage(metaQuery.error) }
    : isRefusal(recordError)
      ? {
          title: settings ? `Could not load ${entity} settings.` : "Could not load this record.",
          detail: queryErrorMessage(recordError),
        }
      : null;
  if (!settings && documentId !== null && docQuery.isError && docQuery.data === undefined) {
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
    ownMeta === undefined ||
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
      ? applyPrefill(ownMeta, blankValues(meta), searchParams)
      : documentValues(meta, doc);
  const initial = blank;
  const version = typeof doc?.version === "number" ? doc.version : null;
  // Workflow state for the header badge and transition bar: the stored
  // `workflow_state` where the workflow knows it, the initial state for new
  // documents and other drafts. Unrelated to the `status` select.
  const storedWorkflowState =
    doc !== undefined && typeof doc.workflow_state === "string" ? doc.workflow_state : null;
  const workflowState =
    meta.workflow == null
      ? null
      : placeInWorkflow(meta.workflow, docStatusOf(doc) ?? 0, storedWorkflowState);
  const workflowStyle =
    workflowState === null
      ? null
      : (meta.workflow?.states.find((state) => state.name === workflowState)?.style ?? null);
  const title = settings || doc === undefined ? null : recordTitle(meta, doc);
  const rawName = doc?.name;
  const docName = settings || typeof rawName !== "string" || rawName === "" ? null : rawName;
  const statusValue = doc !== undefined && typeof doc.status === "string" ? doc.status : null;
  const statusTone: StatusTone =
    workflowState !== null && meta.workflow !== undefined && meta.workflow !== null
      ? stateStyleTone(workflowStyle)
      : toneForStatus(statusValue ?? "");
  // Document lifecycle (issue 272): engine-managed `docstatus` and the
  // submittable flag from metadata. New documents and settings forms
  // carry no lifecycle state. The key pins the document, not the
  // version: the document hook adopts moved versions without remounting,
  // so announcements and retries survive refetches.
  const docstatus = settings ? null : docStatusOf(doc);
  const isSubmittable = settings ? false : meta.is_submittable === true;

  return (
    <FormBody
      key={`${entity}:${settings ? "settings" : (documentId ?? "new")}`}
      entity={entity}
      meta={ownMeta}
      mayWrite={isSaved ? (rights?.write ?? null) : mayFillIn(meta, ownMeta, settings)}
      onAskRights={
        isSaved && rights === null && rightsQuery.isError ? () => void rightsQuery.refetch() : null
      }
      layout={layout}
      initial={initial}
      doc={doc}
      title={title}
      docName={docName}
      version={version}
      documentId={settings ? settingsDocId : documentId}
      settingsMode={settings}
      statusValue={workflowState ?? statusValue}
      statusTone={statusTone}
      workflowState={settings ? null : workflowState}
      docstatus={docstatus}
      isSubmittable={isSubmittable}
      refused={refused}
      onRetry={() => {
        void metaQuery.refetch();
        if (settings) void settingsQuery.refetch();
        else if (documentId !== null) void docQuery.refetch();
      }}
      reloadDocument={() =>
        (settings ? settingsQuery : docQuery)
          .refetch()
          // A failed refetch still carries the old copy: that is no reload.
          .then((result) => ({ data: result.isError ? undefined : result.data }))
      }
    />
  );
}

interface FormBodyProps {
  entity: string;
  /** The metadata, with what the user may not change read-only. */
  meta: EntityMeta;
  /** Whether the user may change the record; `null` while nobody knows. */
  mayWrite: boolean | null;
  /** Ask once more what they may do, after that failed. */
  onAskRights: (() => void) | null;
  layout: LayoutNode[];
  initial: Record<string, unknown>;
  /** Fresh document for version sync (adopted when the cache moves). */
  doc: Document | undefined;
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
  /** True when the entity moves through Draft → Submitted → Cancelled. */
  isSubmittable?: boolean;
  /** The server no longer hands out what the form shows (403 or 404). */
  refused?: Refusal | null;
  /** Ask for the refused data again. */
  onRetry: () => void;
  reloadDocument: () => Promise<{ data: Document | undefined }>;
}

/** Field locks for the subtree, without threading props through every layout level. */
interface FieldLocks {
  lockedFields: ReadonlySet<string>;
  /** Fields that say themselves why they are locked. */
  explained: ReadonlySet<string>;
  explanation: string | null;
}

const FieldLockContext = createContext<FieldLocks>({
  lockedFields: new Set(),
  explained: new Set(),
  explanation: null,
});

/** What the parts of one form share, without threading it through the layout. */
interface FormFrame {
  /** Amounts of the open document, shown right below its child rows. */
  totals: FieldDef[];
  /** The table they add up: the first one on the form. */
  totalsTable: string | undefined;
  /** Counts failed saves: a tab strip opens the tab with the first problem. */
  failures: number;
  onRowOpenChange: (open: boolean) => void;
  /** What widgets write into other fields, for the next save. */
  writes: ModuleWrites;
}

const FormFrameContext = createContext<FormFrame>({
  totals: [],
  totalsTable: undefined,
  failures: 0,
  onRowOpenChange: () => undefined,
  writes: new ModuleWrites(),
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
  const { t } = useI18n();
  const compact = useIsCompact();
  const pendingLabel = pending?.label ?? pending?.name;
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
      {compact && transitions.length > 1 ? (
        // Several transitions in the pinned bar would fill a small screen.
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button type="button" variant="outline" size="sm" disabled={disabled}>
              <GitBranch aria-hidden="true" />
              {t("form.workflow.actions_label")}
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            align="end"
            className="max-w-[calc(100vw-2rem)]"
            onCloseAutoFocus={keepMovedFocus}
          >
            {transitions.map((transition) => (
              <DropdownMenuItem key={transition.name} onSelect={() => start(transition)}>
                {transition.label ?? transition.name}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      ) : (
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
              {transition.label ?? transition.name}
            </Button>
          ))}
        </div>
      )}
      <Dialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) setPending(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {t("form.workflow.comment_title", { action: pendingLabel ?? "" })}
            </DialogTitle>
            <DialogDescription>{t("form.workflow.comment_body")}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="workflow-comment">{t("form.workflow.comment_label")}</Label>
            <Textarea
              id="workflow-comment"
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              rows={3}
            />
          </div>
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => setPending(null)}>
              {t("form.workflow.comment_cancel")}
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
              {t("form.workflow.comment_confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function FormBody({
  entity,
  meta,
  mayWrite,
  onAskRights,
  layout,
  initial,
  doc,
  title,
  docName,
  version,
  documentId,
  settingsMode = false,
  statusValue,
  statusTone,
  workflowState = null,
  docstatus = null,
  isSubmittable = false,
  refused = null,
  onRetry,
  reloadDocument,
}: FormBodyProps): JSX.Element {
  const { t } = useI18n();
  const [rowOpen, setRowOpen] = useState(false);
  const [links] = useState(() => new PendingLinks());
  const stateField = useMemo(
    () =>
      meta.workflow == null ? null : workflowStateField(meta.workflow, t("workflow.state_label")),
    [meta, t],
  );
  const statusField =
    stateField !== null && workflowState !== null
      ? stateField
      : meta.fields.find((field) => field.name === "status");
  const historyFields = useMemo(
    () => (stateField === null ? meta.fields : [...meta.fields, stateField]),
    [meta, stateField],
  );
  const actions = useDocumentActions({
    entity,
    meta,
    initial,
    doc,
    docName,
    version,
    documentId,
    settingsMode,
    workflowState,
    docstatus,
    isSubmittable,
    mayWrite,
    rowOpen,
    links,
    reloadDocument,
  });
  const {
    form,
    save,
    reset,
    isDirty,
    isSubmitting,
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
    tryAgain,
    tryAgainLabel,
    unsettled,
    refreshNonce,
    userId,
    workflowProblem,
    transitions,
    lock,
    canSubmit,
    canCancel,
    canAmend,
    onTransition,
    onLifecycleAction,
    onReload,
  } = actions;
  // The activity rail shows the document timeline and comment composer
  // (issue 168). The collapsed state persists per user; storage failures
  // fall back to open so the page keeps working without localStorage.
  // This state lives beside the document hook (not in it): the hook
  // owns action state, this owns panel chrome.
  const [activityOpen, setActivityOpen] = useState(() => readActivityOpen(userId));
  const showActivity = documentId !== null;
  const compact = useIsCompact();
  const totals = useMemo(() => documentTotals(meta, layout), [meta, layout]);
  const totalsTable = useMemo(
    () =>
      shownFields(layout).find((name) =>
        meta.fields.some((field) => field.name === name && field.type === "table"),
      ),
    [meta, layout],
  );
  const frame = useMemo<FormFrame>(
    () => ({ totals, totalsTable, failures, onRowOpenChange: setRowOpen, writes: actions.writes }),
    [totals, totalsTable, failures, actions.writes],
  );
  const fieldLocks = useMemo<FieldLocks>(
    () => ({
      lockedFields: lock.fields,
      explained: lock.stateFields,
      explanation: t("form.lock.state", {
        state: choiceLabel(stateField ?? undefined, workflowState ?? ""),
      }),
    }),
    [lock, stateField, workflowState, t],
  );
  // The answer mostly comes at once: a line that is gone again only flickers.
  const isOverdue = useIsOverdue(mayWrite === null);
  const isAskingRights = mayWrite === null && onAskRights === null && !isOverdue;
  useUnsavedChanges(isDirty);
  // Edits that a refusal found stay until Discard, also while retyping them
  // makes the form look clean for a moment.
  const [editsKept, setEditsKept] = useState(false);
  if (refused !== null && isDirty && !editsKept) setEditsKept(true);
  if (refused === null && editsKept) setEditsKept(false);
  const root = useRef<HTMLElement>(null);
  useRevealProblem({
    root,
    failures,
    busy: isSubmitting || transitioning,
    onNothingShown: () => {
      // The field with the problem is not on the page (hidden by the layout
      // or by a condition): name the problem, or Save would do nothing.
      const typed = [...links.all().values()].map((link) => linkProblem(t, link) ?? "");
      const problems = [...errorMessages(form.formState.errors), ...typed];
      if (problems.length === 0) return;
      setServerError(t("form.problem.hidden", { problems: problems.join(" ") }));
      noteFailure();
    },
  });
  const showLifecycle =
    isSubmittable &&
    documentId !== null &&
    lifecycleStatus !== null &&
    (lifecycleStatus === 0 ? canSubmit : lifecycleStatus === 1 ? canCancel : canAmend);
  // On phones "Draft" next to "Draft" is one badge too many.
  const repeatsDocStatus =
    isSubmittable && lifecycleStatus !== null && statusValue === DOC_STATUS_NAMES[lifecycleStatus];
  function toggleActivity(): void {
    const next = !activityOpen;
    setActivityOpen(next);
    writeActivityOpen(userId, next);
  }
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
    // `refreshNonce` re-runs hydration after a same-version server adopt
    // (issue 274): the adopt reset drops widgets back to raw ids.
    const key = `${entity}:${documentId}:${currentVersion ?? 0}:${hydrateNonce}:${refreshNonce}`;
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
        // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
        if (cancelled) return;
        const byField = new Map<string, AttachmentItem[]>();
        for (const item of items) {
          if (item.field_name === null) continue;
          const list = byField.get(item.field_name) ?? [];
          list.push(item);
          byField.set(item.field_name, list);
        }
        for (const name of needs) {
          // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
          if (cancelled) return;
          const rows = byField.get(name) ?? [];
          const field = meta.fields.find((candidate) => candidate.name === name);
          const latest = rows.length > 0 ? rows[rows.length - 1] : undefined;
          // Also the value to compare with: files in place of ids are not an
          // edit, and taking an edit back must leave a clean form.
          form.resetField(name, {
            defaultValue:
              field?.type === "image"
                ? latest !== undefined
                  ? attachmentRefFromItem(latest)
                  : null
                : rows.map(attachmentRefFromItem),
          });
        }
      } catch {
        // Raw ids stay visible as-is; the submit mapping still resolves them.
      }
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
      if (!cancelled) hydratedKey.current = key;
    })();
    return () => {
      cancelled = true;
    };
  }, [entity, documentId, currentVersion, hydrateNonce, refreshNonce, meta, settingsMode, form]);

  // Next to the title on wide screens, pinned within thumb reach on phones.
  const mainActions = (
    <>
      <Button
        type="button"
        variant="ghost"
        disabled={!actions.canDiscard}
        onClick={() => {
          actions.takeHeldUpdate();
          setEditsKept(false);
          // No argument: back to what the server last confirmed, which the
          // form keeps as its defaults. `initial` lags behind a save.
          reset();
          // Files whose names could not be loaded get another try.
          setHydrateNonce((nonce) => nonce + 1);
        }}
      >
        {t("form.actions.discard")}
      </Button>
      <Button
        type="button"
        disabled={isSubmitting || lock.closed || transitioning}
        title={lock.closed ? (lock.reason ?? undefined) : undefined}
        onClick={() => void save()}
      >
        {t(isSubmitting ? "form.actions.saving" : "form.actions.save")}
      </Button>
      {/* Document lifecycle (§11): Submit / Cancel / Amend for
                saved drafts of submittable entities, gated on the
                caller rights from entity metadata. Under a workflow its
                transitions take the place of Submit and Cancel. */}
      {/* eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime */}
      {showLifecycle && lifecycleStatus !== null && documentId !== null && (
        <LifecycleButtons
          docName={docName}
          documentId={documentId}
          docstatus={lifecycleStatus}
          isDirty={isDirty}
          hasValidationErrors={Object.keys(errors).length > 0}
          busy={transitioning || isSubmitting || unsettled}
          onAction={(action, options) => void onLifecycleAction(action, options)}
        />
      )}
      {transitions.length > 0 && (
        <TransitionBar
          transitions={transitions}
          disabled={transitioning || isSubmitting || unsettled}
          onRun={(action, comment) => void onTransition(action, comment)}
        />
      )}
    </>
  );

  // Nothing typed to protect: a record that is gone is not shown on.
  if (refused !== null && !isDirty && !editsKept) {
    return (
      <div role="alert">
        <p>{refused.title}</p>
        <p className="text-sm text-muted-foreground">{refused.detail}</p>
        <Button type="button" variant="outline" onClick={onRetry}>
          Retry
        </Button>
      </div>
    );
  }

  return (
    <section ref={root} aria-label={meta.label} className="mx-auto w-full max-w-7xl">
      {/* No fixed height anywhere here: the title row wraps onto multiple
          lines and the actions row wraps underneath when space runs short,
          so a long title can never overlap the first card (320–1920px). */}
      <div className="mb-1 flex flex-col gap-2">
        <div
          id="form-document-status"
          tabIndex={-1}
          className="flex min-w-0 flex-wrap items-center gap-2 focus:outline-none"
        >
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
                ? t("form.new_record", { entity: meta.label })
                : (title ?? meta.label)}
          </h1>
          {documentId !== null && !(compact && docName === title) && (
            <code className="shrink-0 rounded-sm border border-border bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground">
              {docName ?? documentId}
            </code>
          )}
          {/* Document lifecycle (§11): the engine-managed state badge.
              The workflow state keeps its own badge next to it. */}
          {isSubmittable && lifecycleStatus !== null && <DocStatusBadge status={lifecycleStatus} />}
          {statusValue !== null && !(compact && repeatsDocStatus) && (
            <StatusBadge
              // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
              tone={statusTone ?? toneForStatus(statusValue ?? "")}
              title={`Status: ${choiceLabel(statusField, statusValue)}`}
            >
              {choiceLabel(statusField, statusValue)}
            </StatusBadge>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isDirty && (
            <span
              aria-label={t("form.unsaved")}
              className="inline-flex items-center gap-1.5 text-sm text-muted-foreground"
            >
              <span aria-hidden="true" className="size-2 rounded-full bg-highlight" />
              {t("form.unsaved")}
            </span>
          )}
          <div className="ms-auto flex flex-wrap items-center gap-2">
            {compact ? null : mainActions}
            {/* Module record actions (issue 273): buttons a module
                contributes to `{entity}.form.actions` for its flow
                actions. The kernel passes the document, its lifecycle
                state and a reload helper, and knows nothing about the
                contributing module: without one the slot renders nothing
                and no request is made. */}
            {documentId !== null && (
              <ErrorBoundary
                name="form-actions"
                onError={(error) =>
                  reportError(error, {
                    route: window.location.pathname,
                    entity,
                    boundary: "form-actions",
                  })
                }
              >
                <Slot
                  name={`${entity}.form.actions`}
                  entity={entity}
                  documentId={documentId}
                  doc={doc}
                  docstatus={lifecycleStatus}
                  workflowState={workflowState}
                  canWrite={mayWrite === true}
                  reload={() => {
                    // With edits in the form the new state arrives as a
                    // conflict to look at, not as a replacement.
                    void (isDirty ? reloadDocument() : onReload());
                  }}
                />
              </ErrorBoundary>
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
            <RecordActionsMenu entity={entity} documentId={settingsMode ? null : documentId} />
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label={t(activityOpen ? "activity.hide" : "activity.show")}
              aria-expanded={activityOpen}
              disabled={!showActivity}
              onClick={() => toggleActivity()}
            >
              <PanelRight className="size-4" aria-hidden="true" />
            </Button>
          </div>
        </div>
      </div>
      {workflowProblem !== null && (
        <p
          role="alert"
          className="mb-3 rounded-lg border border-destructive bg-card p-4 text-sm text-destructive"
        >
          {t("error.code.workflow_invalid", { entity: meta.label, problem: workflowProblem })}
        </p>
      )}
      {lock.reason !== null && !isAskingRights && (
        <div className="mb-3 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <p data-testid="form-lock-reason">{lock.reason}</p>
          {onAskRights !== null && (
            <Button type="button" variant="outline" size="sm" onClick={onAskRights}>
              {t("form.lifecycle.retry")}
            </Button>
          )}
        </div>
      )}
      {conflict && (
        <div
          role="alertdialog"
          data-form-problem=""
          tabIndex={-1}
          aria-label={t("form.conflict.title")}
          className="mb-3 rounded-lg border border-destructive bg-card p-4 focus:outline-none"
        >
          <p className="text-sm font-medium">{t("form.conflict.title")}</p>
          <p className="text-sm text-muted-foreground">
            {t(lock.closed ? "form.conflict.body_locked" : "form.conflict.body")}
          </p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void onReload().then(() => setHydrateNonce((nonce) => nonce + 1))}
            className="mt-2"
          >
            {t("form.conflict.reload")}
          </Button>
        </div>
      )}
      {refused !== null && (
        <p role="alert" className="mb-3 text-sm text-destructive">
          {refused.title} {refused.detail}
        </p>
      )}
      {serverError !== null && (
        <div
          role="alert"
          data-form-problem=""
          tabIndex={-1}
          className="mb-3 flex flex-wrap items-center gap-2 text-sm text-destructive focus:outline-none"
        >
          <p className="min-w-0 flex-1 basis-48">{serverError}</p>
          {tryAgain !== null && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={isSubmitting || transitioning}
              onClick={() => void tryAgain()}
            >
              {tryAgainLabel}
            </Button>
          )}
        </div>
      )}
      {/* Action results are announced to assistive tech (issue 272). */}
      <p aria-live="polite" role="status" data-testid="lifecycle-announcement" className="sr-only">
        {announcement}
      </p>
      {/* Single mount: the activity stands beside the form where both fit and
          wraps below it otherwise. Rows need more width than single fields, so
          a document with a table keeps the page to itself for longer. */}
      <div className="flex flex-col items-stretch gap-4 lg:flex-row lg:flex-wrap lg:items-start lg:gap-6">
        <div
          className={cn(
            "min-w-0 lg:shrink lg:grow-[999]",
            totalsTable === undefined ? "lg:basis-80" : "lg:basis-[52rem]",
          )}
        >
          {/* What a module has to say about the saved record, such as an
              address that is missing; empty without one. */}
          {documentId !== null && (
            <ErrorBoundary
              name="form-notices"
              fallback={() => null}
              onError={(error) =>
                reportError(error, {
                  route: window.location.pathname,
                  entity,
                  boundary: "form-notices",
                })
              }
            >
              <Slot
                name={`${entity}.form.notices`}
                entity={entity}
                documentId={documentId}
                doc={doc}
                docstatus={lifecycleStatus}
              />
            </ErrorBoundary>
          )}
          <FormProvider {...form}>
            <form onSubmit={(event) => void save(event)} className="flex flex-col gap-4" noValidate>
              <FieldLockContext.Provider value={fieldLocks}>
                <FormFrameContext.Provider value={frame}>
                  <PendingLinksScope links={links}>
                    <FormNodes
                      entity={entity}
                      meta={meta}
                      nodes={layout}
                      saving={isSubmitting || transitioning}
                      form={form}
                      documentId={settingsMode ? null : documentId}
                    />
                  </PendingLinksScope>
                </FormFrameContext.Provider>
              </FieldLockContext.Provider>
              {/* Plain (non-field) attachments (§20): the entity opts in
                  with `attachments: true`, and the section lists every
                  file on the document — field-bound or not. */}
              {!settingsMode && documentId !== null && meta.has_attachments === true ? (
                <DocumentAttachments entity={entity} documentId={documentId} />
              ) : null}
            </form>
          </FormProvider>
        </div>
        {/* eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime */}
        {activityOpen && showActivity && documentId !== null && (
          <aside
            aria-label={t("activity.title")}
            data-testid="activity-panel"
            className="w-full break-words lg:w-auto lg:min-w-0 lg:grow lg:basis-80"
          >
            <Card>
              <CardHeader>
                <CardTitle className="text-[15px]">{t("activity.title")}</CardTitle>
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
                  <ActivityPanel
                    entity={entity}
                    documentId={documentId}
                    fields={historyFields}
                    {...(doc === undefined ? {} : { doc })}
                  />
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
      {compact && (
        <FormProvider {...form}>
          <FormActionBar total={headlineTotal(totals)}>{mainActions}</FormActionBar>
        </FormProvider>
      )}
    </section>
  );
}

type FormHandle = UseFormReturn<Record<string, unknown>>;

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
    return (
      <FieldControl
        entity={entity}
        def={labelled}
        columns={node.children}
        saving={saving}
        documentId={documentId}
      />
    );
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
  // A failed save opens the tab with the problem if the open one has none.
  const { failures } = useContext(FormFrameContext);
  const links = usePendingLinks();
  const typedLinks = useSyncExternalStore(links.subscribe, links.all);
  const typed = [...typedLinks.values()].map(({ place }) => fieldOf(place));
  const { errors } = useFormState({ control: form.control });
  const [seenFailures, setSeenFailures] = useState(failures);
  if (failures !== seenFailures) {
    setSeenFailures(failures);
    const hasProblem = (tab: LayoutNode): boolean =>
      shownFields([tab]).some((name) => errors[name] !== undefined || typed.includes(name));
    const open = tabs.find((tab) => tab.tab.id === active) ?? tabs[0];
    const troubled = tabs.find(hasProblem);
    if (troubled !== undefined && open !== undefined && !hasProblem(open)) {
      setActive(troubled.tab.id);
    }
  }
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
      {tabs
        // The widget with a typed link stays, hidden: it takes the answer of
        // the search, and still has the text when the tab is opened again.
        .filter((tab) => tab === current || shownFields([tab]).some((name) => typed.includes(name)))
        .map((tab) => (
          <TabsContent
            key={tab.tab.id}
            value={tab.tab.id}
            className="mt-4"
            forceMount
            hidden={tab !== current}
          >
            <FormNodes
              entity={entity}
              meta={meta}
              nodes={tab.children ?? []}
              saving={saving}
              form={form}
              documentId={documentId}
            />
          </TabsContent>
        ))}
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

/** Whether any field of the section shows now; other elements in it always do. */
function hasShownField(
  meta: EntityMeta,
  node: SectionViewProps["node"],
  values: Record<string, unknown>,
): boolean {
  const today = new Date().toISOString().slice(0, 10);
  return (node.children ?? []).some((child) => {
    if (!("field" in child)) return true;
    const def = meta.fields.find((field) => field.name === child.field.field);
    if (def === undefined || isHiddenNode(child)) return false;
    return shouldShowField(def.depends_on ?? null, values, { user: null, today });
  });
}

function SectionView({
  entity,
  meta,
  node,
  saving,
  form,
  documentId,
}: SectionViewProps): JSX.Element | null {
  const values = useWatch({ control: form.control });
  // No empty card, for example on a draft for what only the submit fills in.
  if (!hasShownField(meta, node, values)) return null;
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
        <div className="grid grid-cols-1 gap-x-4 gap-y-6 sm:grid-cols-[repeat(auto-fit,minmax(min(240px,100%),1fr))]">
          {hideLabel ? <HideFieldLabels>{fields}</HideFieldLabels> : fields}
        </div>
      </CardContent>
    </Card>
  );
}

interface FieldControlProps {
  entity: string;
  def: FieldDef;
  /** The layout's `column` nodes below a table field. */
  columns: LayoutNode[] | undefined;
  saving: boolean;
  /** Owning document, or `null` on a new form (uploads stay pending). */
  documentId: string | null;
}

function FieldControl(props: FieldControlProps): JSX.Element | null {
  const { entity, def } = props;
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
      <FieldControlInner {...props} />
    </ErrorBoundary>
  );
}

function FieldControlInner({
  entity,
  def,
  columns,
  saving,
  documentId,
}: FieldControlProps): JSX.Element | null {
  const { control, watch, setValue } = useFormContext<Record<string, unknown>>();
  const { lockedFields, explained, explanation } = useContext(FieldLockContext);
  const { totals, totalsTable, onRowOpenChange, writes } = useContext(FormFrameContext);
  const compact = useIsCompact();
  const { language } = useI18n();
  const locked = lockedFields.has(def.name);
  const Widget = useWidget(entity, def.name, def.type);
  const linkExtras = useLinkExtras();
  const values = watch();
  const today = useMemo(() => new Date().toISOString().slice(0, 10), []);
  const applies = (field: FieldDef): boolean =>
    shouldShowField(field.depends_on ?? null, values, { user: null, today });
  if (!applies(def)) return null;
  const shownTotals = totals.filter(applies);
  if (Widget === undefined) {
    return (
      <p role="note" className="text-sm text-muted-foreground">
        Unsupported field type “{def.type}” for {def.label ?? def.name}.
      </p>
    );
  }
  const Resolved: ComponentType<ExtraWidgetProps> = Widget;
  const siblingField = def.type === "dynamic_link" ? dynamicSiblingField(def) : null;
  const lockNote = explained.has(def.name) ? (
    <p className="text-xs text-muted-foreground">{explanation}</p>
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
                readOnly={def.read_only === true || locked}
                disabled={saving}
                error={fieldState.error?.message}
                formValues={values}
                locale={language}
                {...linkExtras(def)}
              />
              {lockNote}
            </>
          );
        }
        const control = (
          <>
            <Resolved
              def={def}
              value={field.value ?? null}
              onChange={(next) => {
                writes.edited(def.name);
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
              readOnly={def.read_only === true || locked}
              disabled={saving}
              error={fieldState.error?.message}
              formValues={values}
              setFormValue={(name, next, options) => {
                writes.written(name, next, options?.unknown);
                setValue(name, next, { shouldDirty: true });
              }}
              locale={language}
              {...linkExtras(def)}
              {...attachmentExtras(def, entity, documentId)}
              {...(def.type === "table"
                ? {
                    columnExtras: linkExtras,
                    viewColumns: columns,
                    // Phones repeat them below every table, where the next
                    // section is far away; one place is enough beside a grid.
                    totals: compact || def.name === totalsTable ? shownTotals : [],
                    headlineTotal: headlineTotal(shownTotals)?.name,
                    totalsStale: fieldState.isDirty,
                    rowErrors: rowErrors(fieldState.error),
                    onEditingChange: onRowOpenChange,
                  }
                : {})}
            />
            {lockNote}
          </>
        );
        // Rows need the width of the whole section, also in a form without a view.
        return def.type === "table" ? (
          <div className="col-span-full min-w-0">{control}</div>
        ) : (
          control
        );
      }}
    />
  );
}

/** Messages of a child table's cells, from the form's nested error tree. */
function rowErrors(error: unknown): RowErrors {
  if (!Array.isArray(error)) return [];
  return Array.from(error, (row: unknown) => {
    if (typeof row !== "object" || row === null) return undefined;
    return Object.fromEntries(
      Object.entries(row).map(([column, cell]) => [column, errorMessages(cell).join(" ")]),
    );
  });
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
  const target = typeof record.target === "string" ? record.target : "";
  const id = typeof record.id === "string" ? record.id : "";
  writeUuid(id === "" ? null : id);
  setSibling(siblingField, target, { shouldDirty: true });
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
function confirmStoredRemoval(previous: unknown, next: unknown, label: string): unknown {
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
 * Stored files whose last step got no answer. They may be attached already, so
 * the same file picked again goes on from there instead of being stored twice.
 */
const openUploads = new Map<string, string>();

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
  const wish = JSON.stringify([
    entity,
    documentId,
    fieldName,
    file.name,
    file.size,
    file.lastModified,
  ]);
  const id =
    openUploads.get(wish) ?? (await storeFile(entity, documentId, fieldName, file, signal));
  try {
    const done = await getApi().finalizeAttachmentUpload(entity, id, {});
    const full = await getApi().getAttachment(entity, done.id);
    openUploads.delete(wish);
    return attachmentRefFromItem(full);
  } catch (caught) {
    if (isOutcomeUnknown(caught)) openUploads.set(wish, id);
    else openUploads.delete(wish);
    throw caught;
  }
}

/** Put the bytes into storage; what is not finalized afterwards is cleaned up by the server. */
async function storeFile(
  entity: string,
  documentId: string | null,
  fieldName: string | null,
  file: File,
  signal: AbortSignal,
): Promise<string> {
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
  return started.id;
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
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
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
