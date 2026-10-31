import { useMemo, useRef, useState } from "react";
import type { ComponentType, JSX } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Controller, FormProvider, useForm, useFormContext } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { ArrowLeft, MoreHorizontal, PanelRight } from "lucide-react";
import {
  ApiError,
  buildZodSchema,
  fieldLabel,
  recordTitle,
  shouldShowField,
  Slot,
  useSessionStore,
  useUiStore,
  useWidget,
  type Document,
  type EntityMeta,
  type FieldDef,
  type FieldValidationError,
  type LayoutNode,
  type WidgetProps,
} from "@justerp/engine";
import type { DynamicLinkWidgetExtra, LinkOption, LinkWidgetExtra } from "@justerp/ui";
import {
  Button,
  buttonVariants,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  ErrorBoundary,
  HideFieldLabels,
  LINK_LABEL_TTL_MS,
  Skeleton,
  StatusBadge,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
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
import { reportError } from "../app/reportError.js";

/** Registry widgets accept their search extras on top of base widget props. */
type ExtraWidgetProps = WidgetProps & Partial<LinkWidgetExtra> & Partial<DynamicLinkWidgetExtra>;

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
 */
function submitPayload(meta: EntityMeta, values: Record<string, unknown>): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const field of meta.fields) {
    if (!isEditable(field)) continue;
    const value: unknown = values[field.name];
    if (value === null || value === undefined) continue;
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
  const title = settings || doc === undefined ? null : recordTitle(meta, doc);
  const rawName = doc?.["name"];
  const docName = settings || typeof rawName !== "string" || rawName === "" ? null : rawName;
  const statusValue = doc !== undefined && typeof doc["status"] === "string" ? doc["status"] : null;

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
      statusValue={statusValue}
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
  reloadDocument: () => Promise<{ data: Document | undefined }>;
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
  reloadDocument,
}: FormBodyProps): JSX.Element {
  const navigate = useNavigate();
  const pushToast = useUiStore((state) => state.pushToast);
  const [serverError, setServerError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [currentVersion, setCurrentVersion] = useState<number | null>(version);
  // The activity rail shows the document timeline and comment composer
  // (issue 168). The collapsed state persists per user; storage failures
  // fall back to open so the page keeps working without localStorage.
  const userId = useSessionStore((state) => state.userId);
  const [activityOpen, setActivityOpen] = useState(() => readActivityOpen(userId));
  const showActivity = documentId !== null;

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
    formState: { isDirty, isSubmitting },
  } = form;

  async function onSubmit(values: Record<string, unknown>): Promise<void> {
    setServerError(null);
    setConflict(false);
    const payload = submitPayload(meta, values);
    try {
      if (!settingsMode && documentId === null) {
        const created = await getApi().createDocument(entity, payload);
        pushToast({ title: "Saved", variant: "success" });
        const id: unknown = created["id"];
        if (typeof id === "string" && id !== "") {
          navigate(`/app/${entity}/${encodeURIComponent(id)}`, { replace: true });
        }
        return;
      }
      if (currentVersion === null) {
        setServerError("This record has no version — reload and try again.");
        return;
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
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 400) {
        const stray = applyFieldErrors(meta, caught.fieldErrors, setError);
        if (stray.length > 0 || caught.fieldErrors.length === 0) {
          setServerError([caught.message, ...stray].join(" "));
        }
        return;
      }
      if (caught instanceof ApiError && caught.status === 409) {
        // A duplicate carries field errors (details.field); only a version
        // conflict shows the "changed by someone else" banner.
        if (caught.fieldErrors.length > 0) {
          const stray = applyFieldErrors(meta, caught.fieldErrors, setError);
          if (stray.length > 0) {
            setServerError([caught.message, ...stray].join(" "));
          }
          return;
        }
        setConflict(true);
        return;
      }
      setServerError(caught instanceof Error ? caught.message : "Save failed.");
    }
  }

  async function onReload(): Promise<void> {
    setConflict(false);
    setServerError(null);
    // Refetch may resolve with a reference-equal cache snapshot, which would
    // not retrigger the reset effect — reset explicitly from fresh data.
    const { data } = await reloadDocument();
    if (data !== undefined) {
      reset(documentValues(meta, data));
      const nextVersion: unknown = data["version"];
      setCurrentVersion(typeof nextVersion === "number" ? nextVersion : null);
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
          {statusValue !== null && (
            <StatusBadge tone={toneForStatus(statusValue)} title={`Status: ${statusValue}`}>
              {statusValue}
            </StatusBadge>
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
              disabled={isSubmitting}
              onClick={() => void handleSubmit((values) => onSubmit(values))()}
            >
              {isSubmitting ? "Saving…" : "Save"}
            </Button>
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
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button type="button" variant="ghost" size="icon" aria-label="More actions">
                  <MoreHorizontal className="size-4" aria-hidden="true" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem disabled>No additional actions</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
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
        <p role="alert" className="mb-3 text-sm text-destructive">
          {serverError}
        </p>
      )}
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
              <FormNodes
                entity={entity}
                meta={meta}
                nodes={layout}
                saving={isSubmitting}
                form={form}
              />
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
          core.WebhookSubscription, issue #55): nothing renders unless an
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

function FormNodes({ entity, meta, nodes, saving, form }: FormNodesProps): JSX.Element {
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
}

function LayoutNodeView({
  entity,
  meta,
  node,
  saving,
  form,
}: LayoutNodeViewProps): JSX.Element | null {
  if ("tab" in node) {
    return <TabSet entity={entity} meta={meta} node={node} saving={saving} form={form} />;
  }
  if ("section" in node) {
    return <SectionView entity={entity} meta={meta} node={node} saving={saving} form={form} />;
  }
  if ("field" in node) {
    const def = meta.fields.find((field) => field.name === node.field.field);
    if (def === undefined) return null;
    // A tenant layout rename (`set_props { label }`, #41) wins over the
    // field definition, like the list renderer already does for columns.
    const labelled = node.field.label !== undefined ? { ...def, label: node.field.label } : def;
    return <FieldControl entity={entity} def={labelled} saving={saving} />;
  }
  return null;
}

interface TabSetProps {
  entity: string;
  meta: EntityMeta;
  node: Extract<LayoutNode, { tab: unknown }>;
  saving: boolean;
  form: FormHandle;
}

function TabSet({ entity, meta, node, saving, form }: TabSetProps): JSX.Element {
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

function SectionView({ entity, meta, node, saving, form }: SectionViewProps): JSX.Element {
  const hideLabel = isRedundantLabel(meta, node);
  const fields = (
    <FormNodes
      entity={entity}
      meta={meta}
      nodes={node.children ?? []}
      saving={saving}
      form={form}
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
}

function FieldControl({ entity, def, saving }: FieldControlProps): JSX.Element | null {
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
      <FieldControlInner entity={entity} def={def} saving={saving} />
    </ErrorBoundary>
  );
}

function FieldControlInner({ entity, def, saving }: FieldControlProps): JSX.Element | null {
  const { control, watch, setValue } = useFormContext<Record<string, unknown>>();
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
            <Resolved
              def={def}
              value={dynamicValue(field.value, values[siblingField])}
              onChange={(next) => writeDynamicValue(next, field.onChange, siblingField, setValue)}
              readOnly={def.read_only}
              disabled={saving}
              error={fieldState.error?.message}
              {...linkExtras(def, targetMetaCache.current, linkLabelCache.current)}
            />
          );
        }
        return (
          <Resolved
            def={def}
            value={field.value ?? null}
            onChange={field.onChange}
            readOnly={def.read_only}
            disabled={saving}
            error={fieldState.error?.message}
            {...linkExtras(def, targetMetaCache.current, linkLabelCache.current)}
          />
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
