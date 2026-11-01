import { useState } from "react";
import type { JSX } from "react";
import { RotateCcw } from "lucide-react";
import { Button, Input, Label } from "@justerp/ui";
import { useI18n, type FieldDef } from "@justerp/engine";
import { useEntityMeta } from "../engine/metadata.js";
import {
  useCreatePropertyOverride,
  useCustomizations,
  useDeletePropertyOverride,
  useUpdatePropertyOverride,
} from "../engine/customizations.js";

/** Properties a tenant may change on a module-defined field (issue #41). */
const EDITABLE = [
  "label",
  "required",
  "read_only",
  "in_list_view",
  "in_filter",
  "default",
] as const;
type EditableProperty = (typeof EDITABLE)[number];

const PROPERTY_HELP_KEY: Record<EditableProperty, string> = {
  label: "custom.fields.help_label",
  required: "custom.fields.help_required",
  read_only: "custom.fields.help_readonly",
  in_list_view: "custom.fields.help_list",
  in_filter: "custom.fields.help_filter",
  default: "custom.fields.help_default",
};

function fieldValue(field: FieldDef, property: EditableProperty): string | boolean | null {
  switch (property) {
    case "label":
      return field.label ?? null;
    case "required":
      return field.required ?? false;
    case "read_only":
      return field.read_only ?? false;
    case "in_list_view":
      return field.in_list_view ?? true;
    case "in_filter":
      return field.in_filter ?? false;
    case "default":
      return (field.default ?? null) as string | boolean | null;
  }
}

/** Why a control is locked: the layer rules only allow tightening. */
function lockedReason(
  field: FieldDef,
  property: EditableProperty,
  t: (key: string) => string,
): string | null {
  switch (property) {
    case "label":
    case "default":
      return null;
    case "required":
      return field.required ? t("custom.fields.locked_required") : null;
    case "read_only":
      return (field.read_only ?? false) ? t("custom.fields.locked_readonly") : null;
    case "in_list_view":
      return (field.in_list_view ?? true) ? null : t("custom.fields.locked_list");
    case "in_filter":
      return (field.in_filter ?? false) ? null : t("custom.fields.locked_filter");
  }
}

function FieldRow({ entity, field }: { entity: string; field: FieldDef }): JSX.Element {
  const { t } = useI18n();
  const { data: items = [] } = useCustomizations(entity, "property_override");
  const createOverride = useCreatePropertyOverride(entity);
  const updateOverride = useUpdatePropertyOverride(entity);
  const deleteOverride = useDeletePropertyOverride(entity);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  const existing = items.find((item: { target: string }) => item.target === field.name) ?? null;
  const saving = createOverride.isPending || updateOverride.isPending || deleteOverride.isPending;

  const save = (property: EditableProperty, raw: string): void => {
    setError(null);
    let value: string | boolean;
    if (
      property === "required" ||
      property === "read_only" ||
      property === "in_list_view" ||
      property === "in_filter"
    ) {
      value = raw === "true";
    } else {
      value = raw;
    }
    const mutate = {
      onError: (e: unknown) =>
        setError(
          e instanceof Error && e.message !== "" ? e.message : t("custom.fields.request_failed"),
        ),
    };
    const payload = (existing?.payload ?? {}) as Record<string, unknown>;
    if (property in payload) {
      updateOverride.mutate({ field: field.name, property, value }, mutate);
    } else {
      createOverride.mutate({ field: field.name, property, value }, mutate);
    }
  };

  const clearAll = (): void => {
    const payload = (existing?.payload ?? {}) as Record<string, unknown>;
    for (const property of Object.keys(payload)) {
      deleteOverride.mutate({ field: field.name, property });
    }
  };

  return (
    <li className="flex flex-col gap-3 rounded-md border border-border bg-card p-3">
      <div className="flex min-h-11 flex-wrap items-center gap-2">
        <span className="text-sm font-semibold">{field.label}</span>
        <code className="text-xs text-muted-foreground">{field.name}</code>
        {existing !== null && !existing.orphaned && (
          <span className="text-xs font-medium text-muted-foreground">
            {t("custom.fields.overridden")}
          </span>
        )}
        {existing?.orphaned === true && (
          <span className="text-xs font-medium text-destructive">
            {t("custom.fields.orphaned", { reason: existing.orphan_reason ?? "" })}
          </span>
        )}
        {existing !== null && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="ms-auto min-h-11"
            disabled={saving}
            aria-label={t("custom.fields.clear_label", { label: field.label })}
            onClick={clearAll}
          >
            <RotateCcw className="size-4" aria-hidden="true" />
            {t("custom.fields.clear")}
          </Button>
        )}
      </div>
      {EDITABLE.map((property) => {
        const reason = lockedReason(field, property, t);
        const current = fieldValue(field, property);
        const draftValue =
          draft[property] ?? (typeof current === "boolean" ? String(current) : (current ?? ""));
        if (reason !== null) {
          return (
            <p key={property} className="text-xs text-muted-foreground">
              <span className="font-medium">{property}</span>
              {t("custom.fields.locked_suffix", { reason })}
            </p>
          );
        }
        if (typeof current === "boolean") {
          return (
            <label key={property} className="flex min-h-11 items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="size-5"
                checked={draftValue === "true"}
                disabled={saving}
                aria-label={t("custom.fields.prop_label", { property, label: field.label })}
                onChange={(event) => {
                  const next = String(event.target.checked);
                  setDraft((prev) => ({ ...prev, [property]: next }));
                  save(property, next);
                }}
              />
              {property}
              <span className="text-xs text-muted-foreground">
                {t(PROPERTY_HELP_KEY[property])}
              </span>
            </label>
          );
        }
        return (
          <div key={property} className="flex flex-col gap-1">
            <Label htmlFor={`override-${field.name}-${property}`}>
              {property}{" "}
              <span className="text-muted-foreground">
                (
                {t("custom.fields.current", {
                  value:
                    current === null || current === "" ? t("custom.fields.dash") : String(current),
                })}
                )
              </span>
            </Label>
            <div className="flex gap-2">
              <Input
                id={`override-${field.name}-${property}`}
                className="min-h-11"
                defaultValue={typeof current === "string" ? current : ""}
                disabled={saving}
                onChange={(event) =>
                  setDraft((prev) => ({ ...prev, [property]: event.target.value }))
                }
                onKeyDown={(event) => {
                  if (event.key === "Enter")
                    save(property, (event.target as HTMLInputElement).value);
                }}
              />
              <Button
                type="button"
                size="sm"
                className="min-h-11 shrink-0"
                disabled={saving}
                aria-label={t("custom.fields.save_label", { property, label: field.label })}
                onClick={() => save(property, draft[property] ?? "")}
              >
                Save
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">{t(PROPERTY_HELP_KEY[property])}</p>
          </div>
        );
      })}
      {error !== null && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </li>
  );
}

/**
 * Field manager (issue #41): property overrides on module-defined fields.
 * The layer rules only allow tightening — properties that would loosen a
 * module constraint render locked with the reason.
 */
export function FieldManager({ entity }: { entity: string }): JSX.Element {
  const { t } = useI18n();
  const metaQuery = useEntityMeta(entity);

  if (metaQuery.isLoading) {
    return <p className="text-sm text-muted-foreground">{t("custom.fields.loading")}</p>;
  }
  if (metaQuery.isError || metaQuery.data?.data == null) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("custom.fields.load_failed")}
      </p>
    );
  }

  const fields = metaQuery.data.data.fields.filter((field) => field.module !== "tenant");
  return (
    <ul className="flex flex-col gap-3" aria-label={t("custom.fields.list_label")}>
      {fields.map((field) => (
        <FieldRow key={field.name} entity={entity} field={field} />
      ))}
    </ul>
  );
}
