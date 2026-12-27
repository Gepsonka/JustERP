/** Label templates: the shipped ones, their changes and the tenant's own. */
import { useI18n, useMayCreate } from "@justerp/engine";
import { Badge, Button, ConfirmDialog, Skeleton } from "@justerp/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Plus, RotateCcw, Tag, Trash2 } from "lucide-react";
import { useRef, useState, type JSX } from "react";
import { Link, useNavigate } from "react-router-dom";
import { localText } from "./definition.js";
import {
  deleteTemplateRow,
  getTemplate,
  labelKeys,
  listEntities,
  listTemplates,
  type TemplateSummary,
} from "./labelsApi.js";

export function TemplatesPage(): JSX.Element {
  const { t, language } = useI18n();
  const navigate = useNavigate();
  const mayCreate = useMayCreate("labels.LabelTemplate");
  const client = useQueryClient();
  const [removing, setRemoving] = useState<TemplateSummary | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  // Where the focus goes after the question: back to the button, or to the
  // heading when the answer makes the button disappear.
  const focusNext = useRef<HTMLElement | null>(null);
  const templates = useQuery({
    queryKey: labelKeys.templates(),
    queryFn: () => listTemplates(),
  });
  const entities = useQuery({
    queryKey: [...labelKeys.all, "entities", language],
    queryFn: () => listEntities(language),
    staleTime: 60_000,
  });
  const remove = useMutation({
    mutationFn: async (key: string) => {
      const detail = await getTemplate(key);
      if (detail.row_id !== null && detail.version !== null) {
        await deleteTemplateRow(detail.row_id, detail.version);
      }
    },
    onSettled: () => client.invalidateQueries({ queryKey: [...labelKeys.all, "templates"] }),
  });
  const entityLabel = (key: string): string =>
    entities.data?.find((item) => item.key === key)?.label ?? key;
  const open = (path: string): void => void navigate(`/labels/templates/${path}`);
  const error = templates.error ?? remove.error;
  const removingTitle = removing === null ? "" : localText(removing.title, language);

  return (
    <div className="flex flex-col gap-4 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1
          ref={heading}
          tabIndex={-1}
          className="flex items-center gap-2 text-2xl font-semibold focus:outline-none"
        >
          <Tag className="size-5" aria-hidden="true" />
          {t("labels.templates.title")}
        </h1>
        {mayCreate ? (
          <Button type="button" onClick={() => open("new")}>
            <Plus className="size-4" aria-hidden="true" />
            {t("labels.templates.new")}
          </Button>
        ) : null}
      </div>
      <p className="max-w-2xl text-sm text-muted-foreground">{t("labels.templates.intro")}</p>
      {error !== null ? (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      ) : null}
      {templates.data === undefined ? (
        templates.error === null ? (
          <Skeleton className="h-40 w-full" />
        ) : null
      ) : templates.data.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("labels.templates.empty")}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border rounded-md border border-border">
          {templates.data.map((template) => {
            const title = localText(template.title, language);
            const path = encodeURIComponent(template.key);
            return (
              <li key={template.key} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <Link to={`/labels/templates/${path}`} className="font-medium hover:underline">
                    {title}
                  </Link>
                  <p className="text-sm text-muted-foreground">
                    {entityLabel(template.entity)}
                    {template.per_row ? ` · ${t("labels.templates.per_row")}` : ""}
                  </p>
                  {template.problem !== null ? (
                    <p className="text-sm text-destructive">
                      {t("labels.templates.problem", { problem: template.problem })}
                    </p>
                  ) : null}
                </div>
                {template.shipped ? (
                  <Badge variant="secondary">
                    {t(template.changed ? "labels.templates.changed" : "labels.templates.shipped")}
                  </Badge>
                ) : null}
                {template.disabled ? (
                  <Badge variant="outline">{t("labels.templates.disabled")}</Badge>
                ) : null}
                {mayCreate ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={t("labels.templates.copy", { title })}
                    onClick={() => open(`new?from=${path}`)}
                  >
                    <Copy className="size-4" aria-hidden="true" />
                  </Button>
                ) : null}
                {!template.shipped || template.changed ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={t(
                      template.shipped ? "labels.templates.reset" : "labels.templates.delete",
                      { title },
                    )}
                    onClick={(event) => {
                      focusNext.current = event.currentTarget;
                      setRemoving(template);
                    }}
                  >
                    {template.shipped ? (
                      <RotateCcw className="size-4" aria-hidden="true" />
                    ) : (
                      <Trash2 className="size-4" aria-hidden="true" />
                    )}
                  </Button>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(next) => {
          if (!next) setRemoving(null);
        }}
        title={t(
          removing?.shipped === true ? "labels.templates.reset" : "labels.templates.delete",
          { title: removingTitle },
        )}
        description={t(
          removing?.shipped === true
            ? "labels.templates.reset_description"
            : "labels.templates.delete_description",
        )}
        confirmLabel={t(
          removing?.shipped === true
            ? "labels.templates.reset_confirm"
            : "labels.templates.delete_confirm",
        )}
        cancelLabel={t("labels.templates.cancel")}
        onConfirm={() => {
          focusNext.current = heading.current;
          if (removing !== null) remove.mutate(removing.key);
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          focusNext.current?.focus();
        }}
      />
    </div>
  );
}
