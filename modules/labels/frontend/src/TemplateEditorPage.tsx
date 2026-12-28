/**
 * Label template editor: settings and elements on the left, the label as
 * it will print on the right. Unsaved work is drawn by the same server code
 * that prints, with a real document where there is one.
 */
import { forgetUnsavedChanges, useI18n, useUnsavedChanges } from "@justerp/engine";
import {
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  CheckWidget,
  DataWidget,
  SelectWidget,
  Skeleton,
} from "@justerp/ui";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Plus, Save, Tag, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type JSX } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  ELEMENT_TYPES,
  addElement,
  elementFor,
  localText,
  newDefinition,
  removeElement,
  stockSize,
  type Definition,
  type LabelElement,
} from "./definition.js";
import { ElementForm } from "./ElementForm.js";
import { FieldPicker } from "./FieldPicker.js";
import { KeepFocusButton } from "./KeepFocusButton.js";
import { HiddenFields, IssueLine, LabelPicture, useIssueText } from "./LabelPreview.js";
import {
  defaultStock,
  getTemplate,
  labelKeys,
  listEntities,
  listFields,
  listStocks,
  previewTemplate,
  saveTemplate,
  type FieldOption,
  type Stock,
  type TemplateDetail,
} from "./labelsApi.js";
import { useDebounced } from "./useDebounced.js";

const NO_ROWS = "-";

export function TemplateEditorPage(): JSX.Element {
  const { templateKey = "new" } = useParams();
  const [search] = useSearchParams();
  const { t, language } = useI18n();
  const isNew = templateKey === "new";
  const from = isNew ? search.get("from") : templateKey;
  const template = useQuery({
    queryKey: labelKeys.template(from ?? ""),
    queryFn: () => getTemplate(from ?? ""),
    enabled: from !== null,
    // The form owns the content from here on.
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
  if (from === null) return <TemplateForm key="new" loaded={null} draft={EMPTY} />;
  if (template.error !== null) {
    return (
      <p role="alert" className="p-6 text-destructive">
        {template.error.message}
      </p>
    );
  }
  if (template.data === undefined) return <Skeleton className="m-6 h-96" />;
  const found = template.data;
  const title = localText(found.title, language);
  // The copy's title is saved: without the text it is the template's own, never empty or a key.
  const copy = t("labels.editor.copy_of", { title });
  const copyTitle = copy === "" || copy === "labels.editor.copy_of" ? title : copy;
  return (
    <TemplateForm
      key={templateKey}
      loaded={isNew ? null : found}
      draft={{
        title: isNew ? copyTitle : title,
        entity: found.entity,
        definition: found.definition,
        disabled: !isNew && found.disabled,
      }}
    />
  );
}

interface Draft {
  title: string;
  entity: string;
  definition: Definition;
  disabled: boolean;
}

const EMPTY: Draft = { title: "", entity: "", definition: newDefinition(), disabled: false };

/** What an element is called in the list: its text or value. */
function elementName(
  element: LabelElement,
  fields: FieldOption[],
  language: string,
  fallback: string,
): string {
  if (element.type === "text") return localText(element.text, language) || fallback;
  const value = typeof element.value === "string" ? element.value : "";
  return (fields.find((field) => field.path === value)?.label ?? value) || fallback;
}

function TemplateForm({
  loaded,
  draft: initial,
}: {
  loaded: TemplateDetail | null;
  draft: Draft;
}): JSX.Element {
  const { t, language } = useI18n();
  const navigate = useNavigate();
  const client = useQueryClient();
  // What the server has, and the same as the form shows it.
  const [saved, setSaved] = useState(loaded);
  const [clean, setClean] = useState(initial);
  const [draft, setDraft] = useState(clean);
  const [selected, setSelected] = useState(initial.definition.elements[0]?.id ?? null);
  const [stockId, setStockId] = useState<string | null>(null);
  const [oneSize, setOneSize] = useState(false);
  const { definition, entity } = draft;
  const dirty = draft !== clean;

  const entities = useQuery({
    queryKey: [...labelKeys.all, "entities", language],
    queryFn: () => listEntities(language),
    staleTime: 60_000,
  });
  const offer = useQuery({
    queryKey: [...labelKeys.all, "fields", entity, definition.rows, language],
    queryFn: () => listFields(entity, definition.rows, language),
    enabled: entity !== "",
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  });
  const stocks = useQuery({ queryKey: labelKeys.stocks, queryFn: listStocks });
  const stock = stocks.data?.find((item) => item.id === stockId) ?? defaultStock(stocks.data ?? []);
  const size = oneSize && stock !== undefined ? stockSize(stock) : null;
  const fields = offer.data?.fields ?? [];

  useUnsavedChanges(dirty);
  const latest = useRef(draft);
  useEffect(() => {
    latest.current = draft;
  }, [draft]);

  const save = useMutation({
    mutationFn: (sent: Draft) =>
      saveTemplate(saved?.key ?? null, {
        ...sent,
        title: sent.title.trim(),
        version: saved?.version ?? null,
      }),
    onSuccess: async (result, sent) => {
      setSaved(result);
      setClean(sent);
      await client.invalidateQueries({ queryKey: [...labelKeys.all, "templates"] });
      // A new template moves to its own page, but never away from input typed
      // while it was being saved: that goes with the next save.
      if (loaded === null && latest.current === sent) {
        forgetUnsavedChanges();
        await navigate(`/labels/templates/${encodeURIComponent(result.key)}`, { replace: true });
      }
    },
  });

  const change = (next: Partial<Draft>): void => setDraft((current) => ({ ...current, ...next }));
  const setDefinition = (next: Definition): void => change({ definition: next });
  const shipped = saved?.shipped === true;
  const entityLabel = entities.data?.find((item) => item.key === entity)?.label ?? entity;

  return (
    <div className="flex flex-col gap-4 p-6">
      <Link
        to="/labels/templates"
        className="flex items-center gap-1 self-start text-sm text-muted-foreground hover:underline"
      >
        <ArrowLeft className="size-4" aria-hidden="true" />
        {t("labels.templates.title")}
      </Link>
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="flex items-center gap-2 text-2xl font-semibold">
          <Tag className="size-5" aria-hidden="true" />
          {draft.title || t("labels.templates.new")}
        </h1>
        <div className="flex items-center gap-3">
          <span className="text-sm text-muted-foreground" aria-live="polite">
            {dirty ? t("labels.editor.unsaved") : save.isSuccess ? t("labels.editor.saved") : null}
          </span>
          <KeepFocusButton
            disabled={!dirty || save.isPending || draft.title.trim() === "" || entity === ""}
            onClick={() => save.mutate(draft)}
          >
            <Save className="size-4" aria-hidden="true" />
            {t("labels.editor.save")}
          </KeepFocusButton>
        </div>
      </div>
      {save.error !== null ? (
        <p role="alert" className="text-sm text-destructive">
          {save.error.message}
        </p>
      ) : null}
      {saved !== null && saved.orphans.length > 0 ? (
        <p role="alert" className="text-sm">
          {t("labels.editor.orphans", { elements: saved.orphans.join(", ") })}
        </p>
      ) : null}
      {saved?.problem != null ? (
        <p role="alert" className="text-sm text-destructive">
          {t("labels.templates.problem", { problem: saved.problem })}
        </p>
      ) : null}
      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="flex flex-col gap-6">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">{t("labels.editor.settings")}</CardTitle>
            </CardHeader>
            <CardContent className="grid gap-4 sm:grid-cols-2">
              <DataWidget
                def={{
                  name: "title",
                  type: "data",
                  label: t("labels.editor.title"),
                  required: true,
                  ...(shipped ? { options: { help: t("labels.editor.shipped_title") } } : {}),
                }}
                value={draft.title}
                readOnly={shipped}
                onChange={(value) => change({ title: typeof value === "string" ? value : "" })}
              />
              {saved === null && initial.entity === "" ? (
                <SelectWidget
                  def={{
                    name: "entity",
                    type: "select",
                    label: t("labels.editor.entity"),
                    required: true,
                    options: {
                      choices: (entities.data ?? []).map((item) => ({
                        value: item.key,
                        label: item.label,
                      })),
                    },
                  }}
                  value={entity}
                  onChange={(value) => {
                    if (typeof value === "string") {
                      change({ entity: value, definition: newDefinition() });
                    }
                  }}
                />
              ) : (
                <DataWidget
                  def={{ name: "entity", type: "data", label: t("labels.editor.entity") }}
                  value={entityLabel}
                  readOnly
                  onChange={() => undefined}
                />
              )}
              {(offer.data?.tables.length ?? 0) > 0 ? (
                <SelectWidget
                  def={{
                    name: "rows",
                    type: "select",
                    label: t("labels.editor.rows"),
                    required: true,
                    options: {
                      choices: [
                        { value: NO_ROWS, label: t("labels.editor.rows.none") },
                        ...(offer.data?.tables ?? []).map((table) => ({
                          value: table.path,
                          label: t("labels.editor.rows.each", { table: table.label }),
                        })),
                      ],
                    },
                  }}
                  value={definition.rows ?? NO_ROWS}
                  onChange={(value) =>
                    setDefinition({
                      ...definition,
                      rows: typeof value === "string" && value !== NO_ROWS ? value : null,
                    })
                  }
                />
              ) : null}
              <FieldPicker
                label={t("labels.editor.quantity")}
                help={t("labels.editor.quantity_help")}
                value={definition.quantity ?? ""}
                fields={fields}
                onChange={(value) =>
                  setDefinition({ ...definition, quantity: value.trim() === "" ? null : value })
                }
              />
              <CheckWidget
                def={{ name: "disabled", type: "check", label: t("labels.editor.disabled") }}
                value={draft.disabled}
                onChange={(value) => change({ disabled: value === true })}
              />
            </CardContent>
          </Card>
          {entity === "" ? null : (
            <Card>
              <CardHeader>
                <CardTitle className="text-base">{t("labels.editor.elements")}</CardTitle>
              </CardHeader>
              <CardContent className="flex flex-col gap-4">
                <div className="flex flex-wrap gap-2">
                  {ELEMENT_TYPES.map((type) => (
                    <Button
                      key={type}
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        const added = addElement(definition, type);
                        setDefinition(added.definition);
                        setSelected(added.id);
                      }}
                    >
                      <Plus className="size-4" aria-hidden="true" />
                      {t(`labels.element.type.${type}`)}
                    </Button>
                  ))}
                </div>
                <ul className="flex flex-col divide-y divide-border rounded-md border border-border">
                  {definition.elements.map((element) => {
                    const type = t(`labels.element.type.${element.type}`);
                    const name = elementName(element, fields, language, type);
                    const open = element.id === selected;
                    const hidden = elementFor(definition, element.id, size)?.hidden === true;
                    return (
                      <li key={element.id}>
                        <div className="flex items-center gap-2 px-3 py-2">
                          <button
                            type="button"
                            aria-expanded={open}
                            className="flex min-w-0 flex-1 items-baseline gap-2 text-left text-sm"
                            onClick={() => setSelected(open ? null : element.id)}
                          >
                            <span
                              className={`truncate font-medium ${hidden ? "text-muted-foreground line-through" : ""}`}
                            >
                              {name}
                            </span>
                            <span className="shrink-0 text-xs text-muted-foreground">{type}</span>
                          </button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            aria-label={t("labels.editor.remove", { name })}
                            disabled={definition.elements.length === 1}
                            onClick={() => setDefinition(removeElement(definition, element.id))}
                          >
                            <Trash2 className="size-4" aria-hidden="true" />
                          </Button>
                        </div>
                        {open ? (
                          <div className="border-t border-border p-4">
                            <ElementForm
                              definition={definition}
                              id={element.id}
                              size={size}
                              fields={fields}
                              onChange={setDefinition}
                            />
                          </div>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              </CardContent>
            </Card>
          )}
        </div>
        {entity === "" || stocks.data === undefined ? null : stock === undefined ? (
          <p role="alert" className="text-sm">
            {t("labels.print.no_stock")}
          </p>
        ) : (
          <EditorPreview
            entity={entity}
            definition={definition}
            fields={fields}
            stocks={stocks.data}
            stock={stock}
            onStock={setStockId}
            oneSize={oneSize}
            onOneSize={setOneSize}
          />
        )}
      </div>
    </div>
  );
}

interface EditorPreviewProps {
  entity: string;
  definition: Definition;
  fields: FieldOption[];
  stocks: Stock[];
  stock: Stock;
  onStock: (id: string) => void;
  oneSize: boolean;
  onOneSize: (oneSize: boolean) => void;
}

function EditorPreview({
  entity,
  definition,
  fields,
  stocks,
  stock,
  onStock,
  oneSize,
  onOneSize,
}: EditorPreviewProps): JSX.Element {
  const { t, language } = useI18n();
  const issueText = useIssueText();
  const input = useDebounced(JSON.stringify({ entity, definition, stock_id: stock.id }));
  const preview = useQuery({
    queryKey: [...labelKeys.all, "editor-preview", input],
    queryFn: () => previewTemplate(JSON.parse(input) as Parameters<typeof previewTemplate>[0]),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const nameOf = (id: string): string => {
    const element = definition.elements.find((item) => item.id === id);
    if (element === undefined) return id;
    return elementName(element, fields, language, t(`labels.element.type.${element.type}`));
  };
  return (
    <Card className="lg:sticky lg:top-4">
      <CardHeader>
        <CardTitle className="text-base">{t("labels.preview.title")}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4" aria-busy={preview.isFetching}>
        <SelectWidget
          def={{
            name: "stock",
            type: "select",
            label: t("labels.print.stock"),
            required: true,
            options: { choices: stocks.map((item) => ({ value: item.id, label: item.title })) },
          }}
          value={stock.id}
          onChange={(value) => {
            if (typeof value === "string") onStock(value);
          }}
        />
        <CheckWidget
          def={{
            name: "one_size",
            type: "check",
            label: t("labels.editor.one_size", { size: stockSize(stock).replace("x", " x ") }),
            options: { help: t("labels.editor.one_size_help") },
          }}
          value={oneSize}
          onChange={(value) => onOneSize(value === true)}
        />
        {preview.error !== null ? (
          <p role="alert" className="text-sm text-destructive">
            {preview.error.message}
          </p>
        ) : preview.data === undefined ? (
          <Skeleton className="h-48 w-full" />
        ) : (
          <>
            <LabelPicture preview={preview.data} />
            {preview.data.sample ? (
              <p className="text-sm text-muted-foreground">{t("labels.preview.sample")}</p>
            ) : null}
            <HiddenFields names={preview.data.hidden} />
            {preview.data.issues.length > 0 ? (
              <ul className="flex flex-col gap-1" aria-label={t("labels.print.problems")}>
                {preview.data.issues.map((issue) => (
                  <IssueLine key={`${issue.element}:${issue.code}`} level={issue.level}>
                    {issue.element !== "" ? (
                      <span className="font-medium">{nameOf(issue.element)}: </span>
                    ) : null}
                    {issueText(issue)}
                  </IssueLine>
                ))}
              </ul>
            ) : null}
          </>
        )}
      </CardContent>
    </Card>
  );
}
