import { fieldLabel, useI18n, type LayoutNode } from "@justerp/engine";
import { Badge, Button, Input, Label } from "@justerp/ui";
import { ArrowDown, ArrowUp, Eye, EyeOff, RotateCcw, Save } from "lucide-react";
import { useEffect, useState, type JSX, type KeyboardEvent } from "react";
import {
  useCreateViewPatch,
  useDeleteViewPatch,
  useUpdateViewPatch,
  useViewPatch,
} from "../engine/customizations.js";
import { useEntityMeta, useEntityView } from "../engine/metadata.js";
import {
  applyDraftToLayout,
  buildOperations,
  createDraft,
  effectiveLabel,
  moveField,
  moveFieldVertical,
  moveSection,
  resetDraft,
  setFieldHidden,
  setFieldLabel,
  type LayoutDraft,
} from "./layoutPatch.js";

export interface FormLayoutEditorProps {
  entity: string;
  /** Short view name (the API normalizes it to the full view key). */
  view?: string;
}

function useErrorMessage(): (error: unknown) => string {
  const { t } = useI18n();
  return (error: unknown): string =>
    error instanceof Error ? error.message : t("custom.layout.request_failed");
}

function sectionLabel(draft: LayoutDraft, sectionId: string): string {
  return draft.sectionLabels[sectionId] ?? sectionId;
}

/**
 * Drag-and-drop layout editor for a record form (issue #41). The editor
 * diffs its working tree against the compiled layout and saves one
 * `view_patch`; "{t("custom.layout.reset")}" deletes the tenant's patches for the
 * view. Keyboard-first (arrow keys move the focused field, with a
 * live-region announcement); drag-and-drop is an enhancement. The preview
 * beside the editor renders the working tree the renderer consumes.
 */
export function FormLayoutEditor({ entity, view = "form" }: FormLayoutEditorProps): JSX.Element {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const metaQuery = useEntityMeta(entity);
  const viewQuery = useEntityView(entity, view);
  const { patch, isLoading: patchLoading } = useViewPatch(entity, view);
  const createPatch = useCreateViewPatch(entity);
  const updatePatch = useUpdateViewPatch(entity);
  const deletePatch = useDeleteViewPatch(entity);
  const [draft, setDraft] = useState<LayoutDraft | null>(null);
  const [loadedAt, setLoadedAt] = useState<number | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");

  const meta = metaQuery.data?.data ?? null;
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  const layout: LayoutNode[] | null = viewQuery.data?.data?.layout ?? null;

  useEffect(() => {
    if (layout === null || meta === null) return;
    if (loadedAt === viewQuery.dataUpdatedAt) return;
    const resolveLabel = (name: string): string => {
      const def = meta.fields.find((field) => field.name === name);
      return def === undefined ? name : fieldLabel(def);
    };
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setDraft(createDraft(layout, resolveLabel));
    setLoadedAt(viewQuery.dataUpdatedAt);
    setRenamingId(null);
  }, [layout, meta, viewQuery.dataUpdatedAt, loadedAt]);

  if (
    metaQuery.isLoading ||
    viewQuery.isLoading ||
    patchLoading ||
    layout === null ||
    draft === null
  ) {
    return <p className="text-sm text-muted-foreground">{t("custom.layout.loading")}</p>;
  }
  if (metaQuery.isError || viewQuery.isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("custom.layout.load_failed")}
      </p>
    );
  }

  const operations = buildOperations(draft);
  const dirty = operations.length > 0;
  const preview = applyDraftToLayout(layout, draft);
  const saveError = createPatch.error ?? updatePatch.error ?? deletePatch.error ?? null;
  const saving = createPatch.isPending || updatePatch.isPending || deletePatch.isPending;

  const announce = (message: string): void => setAnnouncement(message);

  const commitRename = (elementId: string): void => {
    setDraft((current) =>
      current === null ? current : setFieldLabel(current, elementId, renameText),
    );
    setRenamingId(null);
    const field = draft.fields[elementId];
    announce(
      renameText.trim() === "" || renameText.trim() === field?.baseLabel
        ? `Label for ${field?.field ?? elementId} restored.`
        : `Field renamed to ${renameText.trim()}.`,
    );
  };

  const onRowKeyDown = (event: KeyboardEvent<HTMLElement>, elementId: string): void => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    if (renamingId !== null) return;
    event.preventDefault();
    const direction = event.key === "ArrowUp" ? -1 : 1;
    setDraft((current) =>
      current === null ? current : moveFieldVertical(current, elementId, direction),
    );
    const field = draft.fields[elementId];
    announce(
      t("custom.layout.moved", {
        label: field === undefined ? elementId : effectiveLabel(field),
        direction: direction === -1 ? t("custom.layout.up") : t("custom.layout.down"),
      }),
    );
  };

  const onDropField = (elementId: string, toSection: string, toIndex: number): void => {
    setDraft((current) =>
      current === null ? current : moveField(current, elementId, toSection, toIndex),
    );
    const field = draft.fields[elementId];
    announce(
      `${field === undefined ? elementId : effectiveLabel(field)} moved to ${sectionLabel(draft, toSection)}.`,
    );
  };

  const save = (): void => {
    if (patch !== null) {
      updatePatch.mutate({ view, payload: { operations } });
    } else {
      createPatch.mutate({ view, operations });
    }
  };

  const reset = (): void => {
    deletePatch.mutate(view);
    setDraft((current) => (current === null ? current : resetDraft(current)));
    announce(t("custom.layout.reset_announce"));
  };

  const editor = (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">
        {t("custom.layout.hint")}{" "}
        {dirty
          ? t("custom.layout.unsaved", { count: operations.length })
          : t("custom.layout.clean")}{" "}
        {patch === null
          ? t("custom.layout.no_patch")
          : patch.orphaned
            ? t("custom.layout.orphaned_hint")
            : t("custom.layout.has_patch")}
      </p>
      {draft.current.sectionOrder.map((sectionId) => {
        const ids = draft.current.sections[sectionId] ?? [];
        const sectionIndex = draft.current.sectionOrder.indexOf(sectionId);
        return (
          <section key={sectionId} aria-label={sectionLabel(draft, sectionId)}>
            <div className="mb-2 flex min-h-11 items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">{sectionLabel(draft, sectionId)}</h3>
              <div className="flex gap-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="min-h-11 min-w-11"
                  disabled={sectionIndex === 0}
                  aria-label={t("custom.layout.move_section_up", {
                    label: sectionLabel(draft, sectionId),
                  })}
                  onClick={() => {
                    setDraft((current) =>
                      current === null ? current : moveSection(current, sectionId, -1),
                    );
                    announce(
                      t("custom.layout.section_moved_up", {
                        label: sectionLabel(draft, sectionId),
                      }),
                    );
                  }}
                >
                  <ArrowUp className="size-4" aria-hidden="true" />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="min-h-11 min-w-11"
                  disabled={sectionIndex === draft.current.sectionOrder.length - 1}
                  aria-label={t("custom.layout.move_section_down", {
                    label: sectionLabel(draft, sectionId),
                  })}
                  onClick={() => {
                    setDraft((current) =>
                      current === null ? current : moveSection(current, sectionId, 1),
                    );
                    announce(
                      t("custom.layout.section_moved_down", {
                        label: sectionLabel(draft, sectionId),
                      }),
                    );
                  }}
                >
                  <ArrowDown className="size-4" aria-hidden="true" />
                </Button>
              </div>
            </div>
            <ul className="flex flex-col gap-2">
              {ids.map((elementId, index) => {
                const field = draft.fields[elementId];
                if (field === undefined) return null;
                const label = effectiveLabel(field);
                return (
                  // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- pre-existing focusable drag-and-drop row with keyboard reordering; a listbox rework is a separate change
                  <li
                    key={elementId}
                    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- pre-existing focusable drag-and-drop row with keyboard reordering; a listbox rework is a separate change
                    tabIndex={0}
                    aria-label={t("custom.layout.field_label", { label })}
                    className="flex min-h-11 flex-col gap-2 rounded-md border border-border bg-card p-2"
                    onKeyDown={(event) => onRowKeyDown(event, elementId)}
                    onDragOver={(event) => event.preventDefault()}
                    onDrop={(event) => {
                      event.preventDefault();
                      const dragged = event.dataTransfer.getData("text/field-id");
                      if (dragged !== "") onDropField(dragged, sectionId, index);
                    }}
                  >
                    {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions -- drag-and-drop zone; the file input or row controls next to it are the keyboard path */}
                    <div
                      className="flex items-center gap-2"
                      draggable
                      onDragStart={(event) => {
                        event.dataTransfer.setData("text/field-id", elementId);
                        event.dataTransfer.effectAllowed = "move";
                      }}
                    >
                      <span className="min-w-0 flex-1 truncate text-sm font-medium">
                        {label}
                        {field.hidden && (
                          <Badge variant="secondary" className="ms-2">
                            {t("custom.layout.hidden")}
                          </Badge>
                        )}
                        {field.label !== null && (
                          <Badge variant="outline" className="ms-2">
                            {t("custom.layout.renamed")}
                          </Badge>
                        )}
                      </span>
                      <span className="flex shrink-0 gap-1">
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="min-h-11 min-w-11"
                          disabled={index === 0}
                          aria-label={t("custom.layout.move_up", { label })}
                          onClick={() => {
                            setDraft((current) =>
                              current === null
                                ? current
                                : moveFieldVertical(current, elementId, -1),
                            );
                            announce(t("custom.layout.moved_up", { label }));
                          }}
                        >
                          <ArrowUp className="size-4" aria-hidden="true" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="min-h-11 min-w-11"
                          disabled={index === ids.length - 1}
                          aria-label={t("custom.layout.move_down", { label })}
                          onClick={() => {
                            setDraft((current) =>
                              current === null ? current : moveFieldVertical(current, elementId, 1),
                            );
                            announce(t("custom.layout.moved_down", { label }));
                          }}
                        >
                          <ArrowDown className="size-4" aria-hidden="true" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="min-h-11 min-w-11"
                          aria-label={
                            field.hidden
                              ? t("custom.layout.unhide", { label })
                              : t("custom.layout.hide", { label })
                          }
                          onClick={() => {
                            setDraft((current) =>
                              current === null
                                ? current
                                : setFieldHidden(current, elementId, !field.hidden),
                            );
                            announce(
                              field.hidden
                                ? t("custom.layout.unhidden", { label })
                                : t("custom.layout.hidden_announce", { label }),
                            );
                          }}
                        >
                          {field.hidden ? (
                            <Eye className="size-4" aria-hidden="true" />
                          ) : (
                            <EyeOff className="size-4" aria-hidden="true" />
                          )}
                        </Button>
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {renamingId === elementId ? (
                        <>
                          <Label htmlFor={`rename-${elementId}`}>
                            {t("custom.layout.rename_for", { field: field.field })}
                          </Label>
                          <Input
                            id={`rename-${elementId}`}
                            className="min-h-11 max-w-55"
                            defaultValue={label}
                            onChange={(event) => setRenameText(event.target.value)}
                            onKeyDown={(event) => {
                              if (event.key === "Enter") commitRename(elementId);
                              if (event.key === "Escape") setRenamingId(null);
                            }}
                          />
                          <Button
                            type="button"
                            size="sm"
                            className="min-h-11"
                            onClick={() => commitRename(elementId)}
                          >
                            {t("custom.layout.apply")}
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="min-h-11"
                            onClick={() => setRenamingId(null)}
                          >
                            {t("access.common.cancel")}
                          </Button>
                        </>
                      ) : (
                        <Button
                          type="button"
                          variant="link"
                          size="sm"
                          className="min-h-11 px-0"
                          aria-label={t("custom.layout.rename_label", { label })}
                          onClick={() => {
                            setRenamingId(elementId);
                            setRenameText(label);
                          }}
                        >
                          {t("custom.layout.rename")}
                        </Button>
                      )}
                      <label className="flex min-h-11 items-center gap-1 text-xs text-muted-foreground">
                        Move to
                        <select
                          aria-label={t("custom.layout.move_section_label", { label })}
                          className="min-h-11 rounded-md border border-input bg-background px-2 text-sm"
                          value={sectionId}
                          onChange={(event) => {
                            const targetSection = event.target.value;
                            setDraft((current) => {
                              if (current === null) return current;
                              const targetIds = current.current.sections[targetSection] ?? [];
                              return moveField(current, elementId, targetSection, targetIds.length);
                            });
                            announce(
                              t("custom.layout.moved_to", {
                                label,
                                section: sectionLabel(draft, targetSection),
                              }),
                            );
                          }}
                        >
                          {draft.current.sectionOrder.map((optionId) => (
                            <option key={optionId} value={optionId}>
                              {sectionLabel(draft, optionId)}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>
        );
      })}
      {saveError !== null && (
        <p role="alert" className="text-sm text-destructive">
          {errorMessage(saveError)}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="button" className="min-h-11" disabled={!dirty || saving} onClick={save}>
          <Save className="size-4" aria-hidden="true" />
          {t("custom.layout.save")}
        </Button>
        <Button
          type="button"
          variant="outline"
          className="min-h-11"
          disabled={patch === null || saving}
          onClick={reset}
        >
          <RotateCcw className="size-4" aria-hidden="true" />
          {t("custom.layout.reset")}
        </Button>
      </div>
    </div>
  );

  // Display labels resolve like the editor rows: the compiled element label
  // first, then the metadata field label, then the raw field name (#41).
  const resolvePreviewLabel = (name: string): string => {
    const def = meta?.fields.find((field) => field.name === name);
    return def === undefined ? name : fieldLabel(def);
  };
  const previewSections: {
    id: string;
    label: string;
    fields: { key: string; label: string; hidden: boolean }[];
  }[] = [];
  const collectPreview = (nodes: LayoutNode[]): void => {
    for (const node of nodes) {
      if ("section" in node) {
        previewSections.push({
          id: node.section.id,
          label: node.section.label ?? node.section.id,
          fields: (node.children ?? []).flatMap((child, index) => {
            if (!("field" in child)) return [];
            const labelText = child.field.label ?? resolvePreviewLabel(child.field.field);
            return [
              {
                key: `${child.field.id}-${index}`,
                label: labelText,
                hidden: child.field.hidden === true,
              },
            ];
          }),
        });
      }
      if ("children" in node && Array.isArray(node.children)) collectPreview(node.children);
    }
  };
  collectPreview(preview);

  const previewPane = (
    <div aria-label={t("custom.layout.preview_label")}>
      <h3 className="mb-2 text-sm font-semibold">{t("custom.layout.preview")}</h3>
      <div className="flex flex-col gap-3">
        {previewSections.map((section) => {
          return (
            <div key={section.id} className="rounded-md border border-border p-3">
              <p className="mb-2 text-sm font-semibold">{section.label}</p>
              <ul className="flex flex-col gap-1">
                {section.fields.map((field) => {
                  return (
                    <li
                      key={field.key}
                      className="flex items-center gap-2 text-sm text-muted-foreground"
                    >
                      <span className={field.hidden ? "line-through" : undefined}>
                        {field.label}
                      </span>
                      {field.hidden && (
                        <Badge variant="secondary">{t("custom.layout.hidden")}</Badge>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          );
        })}
      </div>
    </div>
  );

  return (
    <div>
      <div aria-live="polite" role="status" className="sr-only">
        {announcement}
      </div>
      <p className="mb-4 rounded-md border border-border bg-muted p-3 text-sm sm:hidden">
        The layout editor needs a wider screen. Your saved layout still applies to this form — below
        is a read-only list of its fields.
      </p>
      <div className="hidden sm:grid sm:grid-cols-2 sm:gap-6">
        {editor}
        {previewPane}
      </div>
      <div className="sm:hidden">
        <ul className="flex flex-col gap-2" aria-label={t("custom.layout.fields_label")}>
          {previewSections.flatMap((section) =>
            section.fields.flatMap((field) =>
              field.hidden
                ? []
                : [
                    <li key={field.key} className="text-sm">
                      {field.label}
                    </li>,
                  ],
            ),
          )}
        </ul>
      </div>
    </div>
  );
}
