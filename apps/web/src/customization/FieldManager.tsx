import { useState } from "react";
import type { JSX } from "react";
import { RotateCcw } from "lucide-react";
import { Button, Input, Label } from "@justerp/ui";
import type { FieldDef } from "@justerp/engine";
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

const PROPERTY_HELP: Record<EditableProperty, string> = {
  label: "Display label shown on forms and lists.",
  required: "You can make an optional field required, not the reverse.",
  read_only: "You can make an editable field read-only, not the reverse.",
  in_list_view: "You can hide a visible column, not show a hidden one.",
  in_filter: "You can remove a field from filters, not add it back.",
  default: "Default value for new records.",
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
function lockedReason(field: FieldDef, property: EditableProperty): string | null {
  switch (property) {
    case "label":
    case "default":
      return null;
    case "required":
      return field.required ? "Already required by the module — a tenant cannot loosen it." : null;
    case "read_only":
      return (field.read_only ?? false)
        ? "Already read-only in the module — a tenant cannot loosen it."
        : null;
    case "in_list_view":
      return (field.in_list_view ?? true)
        ? null
        : "Already hidden from lists by the module — a tenant cannot show it.";
    case "in_filter":
      return (field.in_filter ?? false)
        ? null
        : "Not filterable in the module — a tenant cannot enable it.";
  }
}

function FieldRow({ entity, field }: { entity: string; field: FieldDef }): JSX.Element {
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
      onError: (e: unknown) => setError(e instanceof Error ? e.message : "Request failed."),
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
          <span className="text-xs font-medium text-muted-foreground">Overridden</span>
        )}
        {existing?.orphaned === true && (
          <span className="text-xs font-medium text-destructive">
            Orphaned{existing.orphan_reason !== null ? ` — ${existing.orphan_reason}` : ""} — see
            the Overrides tab
          </span>
        )}
        {existing !== null && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="ml-auto min-h-11"
            disabled={saving}
            aria-label={`Clear overrides for ${field.label}`}
            onClick={clearAll}
          >
            <RotateCcw className="size-4" aria-hidden="true" />
            Clear
          </Button>
        )}
      </div>
      {EDITABLE.map((property) => {
        const reason = lockedReason(field, property);
        const current = fieldValue(field, property);
        const draftValue =
          draft[property] ?? (typeof current === "boolean" ? String(current) : (current ?? ""));
        if (reason !== null) {
          return (
            <p key={property} className="text-xs text-muted-foreground">
              <span className="font-medium">{property}</span>: locked — {reason}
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
                aria-label={`${property} for ${field.label}`}
                onChange={(event) => {
                  const next = String(event.target.checked);
                  setDraft((prev) => ({ ...prev, [property]: next }));
                  save(property, next);
                }}
              />
              {property}
              <span className="text-xs text-muted-foreground">{PROPERTY_HELP[property]}</span>
            </label>
          );
        }
        return (
          <div key={property} className="flex flex-col gap-1">
            <Label htmlFor={`override-${field.name}-${property}`}>
              {property}{" "}
              <span className="text-muted-foreground">
                (current: {current === null || current === "" ? "—" : String(current)})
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
                aria-label={`Save ${property} for ${field.label}`}
                onClick={() => save(property, draft[property] ?? "")}
              >
                Save
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">{PROPERTY_HELP[property]}</p>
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
  const metaQuery = useEntityMeta(entity);

  if (metaQuery.isLoading) {
    return <p className="text-sm text-muted-foreground">Loading fields…</p>;
  }
  if (metaQuery.isError || metaQuery.data?.data == null) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Could not load fields.
      </p>
    );
  }

  const fields = metaQuery.data.data.fields.filter((field) => field.module !== "tenant");
  return (
    <ul className="flex flex-col gap-3" aria-label="Module fields">
      {fields.map((field) => (
        <FieldRow key={field.name} entity={entity} field={field} />
      ))}
    </ul>
  );
}
