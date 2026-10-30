import { useMemo, useRef, useState } from "react";
import type { ComponentType, JSX } from "react";
import { useNavigate } from "react-router-dom";
import { Controller, FormProvider, useForm, useFormContext } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import {
  ApiError,
  buildZodSchema,
  recordTitle,
  shouldShowField,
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
import { getApi } from "../app/api.js";
import { useDocument, useEntityMeta, useEntityView } from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";

/** Registry widgets accept their search extras on top of base widget props. */
type ExtraWidgetProps = WidgetProps & Partial<LinkWidgetExtra> & Partial<DynamicLinkWidgetExtra>;

/** Surface the server message (notably 403 titles) in the error path. */
function queryErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unknown error";
}

export interface FormViewProps {
  entity: string;
  /** Document id, or `null` for a new document. */
  documentId: string | null;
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
export function FormView({ entity, documentId }: FormViewProps): JSX.Element {
  const metaQuery = useEntityMeta(entity);
  const viewQuery = useEntityView(entity, "form");
  const docQuery = useDocument(entity, documentId);
  // Live updates arrive as invalidation hints and refetch through the API.
  useRealtimeInvalidation({ entities: [entity], documentId });

  const meta = metaQuery.data?.data;
  const doc = documentId === null ? undefined : docQuery.data;

  // NB: on query error `data` stays `undefined`, so the error branches must
  // come first — otherwise a 403 hangs on "Loading…" instead of rendering.
  if (metaQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load {entity}.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(metaQuery.error)}</p>
        <button type="button" onClick={() => void metaQuery.refetch()}>
          Retry
        </button>
      </div>
    );
  }
  if (documentId !== null && docQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load this record.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(docQuery.error)}</p>
        <button type="button" onClick={() => void docQuery.refetch()}>
          Retry
        </button>
      </div>
    );
  }
  if (
    metaQuery.isPending ||
    meta === undefined ||
    viewQuery.isPending ||
    (documentId !== null && doc === undefined)
  ) {
    return <p role="status">Loading…</p>;
  }

  const layout = viewQuery.data?.data.layout ?? synthesizedLayout(meta);
  const initial =
    documentId === null || doc === undefined ? blankValues(meta) : documentValues(meta, doc);
  const version = typeof doc?.["version"] === "number" ? doc["version"] : null;
  const title = documentId === null || doc === undefined ? null : recordTitle(meta, doc);

  return (
    <FormBody
      key={`${entity}:${documentId ?? "new"}:${version ?? 0}`}
      entity={entity}
      meta={meta}
      layout={layout}
      initial={initial}
      title={title}
      version={version}
      documentId={documentId}
      reloadDocument={() => docQuery.refetch()}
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
  version: number | null;
  documentId: string | null;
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
  version,
  documentId,
  reloadDocument,
}: FormBodyProps): JSX.Element {
  const navigate = useNavigate();
  const pushToast = useUiStore((state) => state.pushToast);
  const [serverError, setServerError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [currentVersion, setCurrentVersion] = useState<number | null>(version);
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
      if (documentId === null) {
        const created = await getApi().createDocument(entity, payload);
        pushToast({ title: "Saved", variant: "success" });
        const id: unknown = created["id"];
        if (typeof id === "string" && id !== "") {
          navigate(`/app/${entity}/${encodeURIComponent(id)}`, { replace: true });
        }
      } else {
        if (currentVersion === null) {
          setServerError("This record has no version — reload and try again.");
          return;
        }
        const saved = await getApi().updateDocument(entity, documentId, {
          ...payload,
          version: currentVersion,
        });
        const nextVersion: unknown = saved["version"];
        setCurrentVersion(typeof nextVersion === "number" ? nextVersion : currentVersion);
        reset(values);
        pushToast({ title: "Saved", variant: "success" });
      }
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
    <section aria-label={meta.label}>
      <div className="mb-3 flex items-center gap-2">
        <h1 className="text-lg font-semibold">
          {documentId === null ? `New ${meta.label}` : (title ?? meta.label)}
        </h1>
        {isDirty && (
          <span
            aria-label="Unsaved changes"
            title="Unsaved changes"
            className="inline-block h-2 w-2 rounded-full bg-highlight"
          />
        )}
      </div>
      {conflict && (
        <div
          role="alertdialog"
          aria-label="This record was changed by someone else"
          className="mb-3 rounded-md border border-destructive bg-card p-3"
        >
          <p className="text-sm font-medium">This record was changed by someone else.</p>
          <p className="text-sm text-muted-foreground">
            Reload to see their changes, then re-apply yours.
          </p>
          <button
            type="button"
            onClick={() => void onReload()}
            className="mt-2 rounded-md border border-input px-3 py-1 text-sm"
          >
            Reload
          </button>
        </div>
      )}
      {serverError !== null && (
        <p role="alert" className="mb-3 text-sm text-destructive">
          {serverError}
        </p>
      )}
      <FormProvider {...form}>
        <form
          onSubmit={(event) => void handleSubmit((values) => onSubmit(values))(event)}
          className="flex flex-col gap-4"
          noValidate
        >
          <FormNodes entity={entity} meta={meta} nodes={layout} saving={isSubmitting} form={form} />
          <div>
            <button
              type="submit"
              disabled={isSubmitting}
              className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
            >
              {isSubmitting ? "Saving…" : "Save"}
            </button>
          </div>
        </form>
      </FormProvider>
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

function FormNodes({ entity, meta, nodes, saving, form }: FormNodesProps): JSX.Element {
  return (
    <>
      {nodes.map((node, index) => (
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
  return `column:${node.column.id}:${index}`;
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
    return <FieldControl entity={entity} def={def} saving={saving} />;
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
  const [active, setActive] = useState(0);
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
  const current = tabs[Math.min(active, tabs.length - 1)];
  return (
    <div>
      <div
        role="tablist"
        aria-label={node.tab.label ?? "Tabs"}
        className="mb-3 flex gap-1 border-b border-border"
      >
        {tabs.map((tab, index) => (
          <button
            key={tab.tab.id}
            type="button"
            role="tab"
            aria-selected={index === active}
            onClick={() => setActive(index)}
            className={`rounded-t-md px-3 py-1.5 text-sm ${index === active ? "bg-accent text-accent-foreground" : "text-muted-foreground hover:bg-muted"}`}
          >
            {tab.tab.label ?? tab.tab.id}
          </button>
        ))}
      </div>
      <div role="tabpanel">
        {current === undefined ? null : (
          <FormNodes
            entity={entity}
            meta={meta}
            nodes={current.children ?? []}
            saving={saving}
            form={form}
          />
        )}
      </div>
    </div>
  );
}

interface SectionViewProps {
  entity: string;
  meta: EntityMeta;
  node: Extract<LayoutNode, { section: unknown }>;
  saving: boolean;
  form: FormHandle;
}

function SectionView({ entity, meta, node, saving, form }: SectionViewProps): JSX.Element {
  const columns = node.section.columns ?? 1;
  return (
    <section
      aria-label={node.section.label ?? node.section.id}
      className="rounded-md border border-border bg-card p-4"
    >
      {node.section.label !== undefined && (
        <h2 className="mb-3 text-sm font-semibold">{node.section.label}</h2>
      )}
      <div
        className="grid gap-4"
        style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
      >
        <FormNodes
          entity={entity}
          meta={meta}
          nodes={node.children ?? []}
          saving={saving}
          form={form}
        />
      </div>
    </section>
  );
}

interface FieldControlProps {
  entity: string;
  def: FieldDef;
  saving: boolean;
}

function FieldControl({ entity, def, saving }: FieldControlProps): JSX.Element | null {
  const { control, watch } = useFormContext<Record<string, unknown>>();
  const Widget = useWidget(entity, def.name, def.type);
  const targetMetaCache = useRef(new Map<string, EntityMeta>());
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
  return (
    <Controller
      name={def.name}
      control={control}
      render={({ field, fieldState }) => (
        <Resolved
          def={def}
          value={field.value ?? null}
          onChange={field.onChange}
          readOnly={def.read_only}
          disabled={saving}
          error={fieldState.error?.message}
          {...linkExtras(entity, def, targetMetaCache.current)}
        />
      )}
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

async function searchTarget(
  target: string,
  cache: Map<string, EntityMeta>,
  query: string,
  signal: AbortSignal,
): Promise<LinkOption[]> {
  let targetMeta = cache.get(target);
  if (targetMeta === undefined) {
    const result = await getApi().getMeta(target, { signal });
    targetMeta = result.data;
    cache.set(target, targetMeta);
  }
  const titleField = targetMeta.title_field ?? targetMeta.search_fields?.[0];
  const needle = query.trim();
  const page = await getApi().listDocuments(target, {
    ...(needle === "" || titleField === undefined
      ? {}
      : { filters: { field: titleField, op: "like", value: `%${needle}%` } }),
    fields: titleField === undefined ? "id" : `id,${titleField}`,
    limit: 10,
    signal,
  });
  return page.items.map((item) => {
    const id: unknown = item["id"];
    const label: unknown = titleField === undefined ? undefined : item[titleField];
    return {
      id: typeof id === "string" ? id : String(id ?? ""),
      label: typeof label === "string" ? label : String(id ?? ""),
    };
  });
}

/** Search callbacks for link fields; other types get no extras. */
function linkExtras(
  _entity: string,
  def: FieldDef,
  cache: Map<string, EntityMeta>,
): Partial<LinkWidgetExtra> & Partial<DynamicLinkWidgetExtra> {
  if (def.type === "link") {
    const target = linkTarget(def);
    if (target === null) return {};
    return {
      onSearch: (query: string, signal: AbortSignal) => searchTarget(target, cache, query, signal),
    };
  }
  if (def.type === "dynamic_link") {
    const targets = targetList(def);
    if (targets.length === 0) return {};
    return {
      targets: targets.map((key) => ({ key, label: key })),
      onSearchTarget: (target: string, query: string, signal: AbortSignal) =>
        searchTarget(target, cache, query, signal),
    };
  }
  return {};
}
