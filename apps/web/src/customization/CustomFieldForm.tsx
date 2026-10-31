import { useEffect, useState } from "react";
import type { JSX } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { zodResolver } from "@hookform/resolvers/zod";
import { ApiError, type CustomField } from "@justerp/engine";
import {
  Button,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Switch,
  Textarea,
} from "@justerp/ui";

/** Custom field types the API accepts for this ticket (#13). */
export const CUSTOM_FIELD_TYPES = [
  "data",
  "text",
  "int",
  "decimal",
  "check",
  "date",
  "select",
] as const;

export type CustomFieldType = (typeof CUSTOM_FIELD_TYPES)[number];

const NAME_PATTERN = /^[a-z][a-z0-9_]{1,40}$/;

const formSchema = z.object({
  label: z
    .string()
    .trim()
    .min(1, "Enter a label.")
    .max(120, "Keep the label under 120 characters."),
  name: z
    .string()
    .trim()
    .min(2, "Use at least 2 characters.")
    .max(41, "Keep the name under 41 characters.")
    .regex(NAME_PATTERN, "Lowercase letters, digits, and underscores; must start with a letter."),
  type: z.enum(CUSTOM_FIELD_TYPES),
  optionsText: z.string(),
  required: z.boolean(),
  inListView: z.boolean(),
  helpText: z.string().max(500, "Keep help text under 500 characters."),
});

type FormValues = z.infer<typeof formSchema>;

export interface CustomFieldSubmit {
  label: string;
  name: string;
  type: CustomFieldType;
  options: string[] | null;
  required: boolean;
  in_list_view: boolean;
  help_text: string | null;
}

/** `label` → `name`: lowercase, non-alphanumerics to `_`, trimmed. */
export function deriveFieldName(label: string): string {
  const snake = label
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .replace(/_+/g, "_");
  if (/^[a-z]/.test(snake)) return snake.slice(0, 41);
  return `field_${snake}`.slice(0, 41);
}

function optionsFromText(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

export interface CustomFieldFormProps {
  /** Field being edited, or null when adding. Type and name are immutable. */
  editing: CustomField | null;
  pending: boolean;
  onSubmit: (values: CustomFieldSubmit) => void | Promise<unknown>;
}

/**
 * Add/edit form for one tenant custom field (#13). The name derives from
 * the label but stays editable; server field errors land on the matching
 * control through `setError` in the parent via the returned form handle.
 */
export function CustomFieldForm({ editing, pending, onSubmit }: CustomFieldFormProps): JSX.Element {
  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      label: editing?.label ?? "",
      name: editing?.name ?? "",
      type: (editing?.type as CustomFieldType | undefined) ?? "data",
      optionsText: editing?.options?.join("\n") ?? "",
      required: editing?.required ?? false,
      inListView: editing?.in_list_view ?? true,
      helpText: editing?.help_text ?? "",
    },
  });
  const {
    register,
    handleSubmit,
    setValue,
    setError,
    watch,
    reset,
    formState: { errors },
  } = form;
  const label = watch("label");
  const name = watch("name");
  const type = watch("type");

  // Keep the name derived from the label only until the user edits it.
  useEffect(() => {
    if (editing !== null) return;
    setValue("name", deriveFieldName(label), { shouldValidate: name !== "" });
  }, [label, editing, name, setValue]);

  // Reset when switching between add and edit targets.
  useEffect(() => {
    reset({
      label: editing?.label ?? "",
      name: editing?.name ?? "",
      type: (editing?.type as CustomFieldType | undefined) ?? "data",
      optionsText: editing?.options?.join("\n") ?? "",
      required: editing?.required ?? false,
      inListView: editing?.in_list_view ?? true,
      helpText: editing?.help_text ?? "",
    });
  }, [editing, reset]);

  const [serverError, setServerError] = useState<string | null>(null);

  async function submit(values: FormValues): Promise<void> {
    const options = values.type === "select" ? optionsFromText(values.optionsText) : null;
    setServerError(null);
    await onSubmit({
      label: values.label.trim(),
      name: values.name.trim(),
      type: values.type,
      options,
      required: values.required,
      in_list_view: values.inListView,
      help_text: values.helpText.trim() === "" ? null : values.helpText.trim(),
    });
  }

  /** Map API `errors: [{ field, message }]` onto the matching control. */
  function submitWithServerErrors(event: React.FormEvent): void {
    event.preventDefault();
    void handleSubmit(submit)().catch((caught: unknown) => {
      if (!(caught instanceof ApiError)) {
        setServerError(caught instanceof Error ? caught.message : "Save failed.");
        return;
      }
      let mapped = false;
      for (const item of caught.fieldErrors) {
        if (item.field === "name") setError("name", { message: item.message });
        else if (item.field === "label") setError("label", { message: item.message });
        else if (item.field === "options") setError("optionsText", { message: item.message });
        else if (item.field === "type") setError("type", { message: item.message });
        else if (item.field === "help_text") setError("helpText", { message: item.message });
        else continue;
        mapped = true;
      }
      // Non-field failures (and validation errors without a field) surface
      // as a form-level alert; field failures stay on their controls.
      if (!mapped) setServerError(caught.message);
    });
  }

  return (
    <form
      aria-label={editing === null ? "Add field" : "Edit field"}
      onSubmit={submitWithServerErrors}
    >
      <div className="grid gap-4">
        {serverError !== null && (
          <p role="alert" className="text-sm text-destructive">
            {serverError}
          </p>
        )}
        <div className="grid gap-1.5">
          <Label htmlFor="custom-label">Label</Label>
          <Input
            id="custom-label"
            autoComplete="off"
            placeholder="Loyalty tier"
            {...register("label")}
            aria-invalid={errors.label !== undefined}
          />
          {errors.label !== undefined && (
            <p role="alert" className="text-sm text-destructive">
              {errors.label.message}
            </p>
          )}
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="custom-name">Field name</Label>
          <Input
            id="custom-name"
            autoComplete="off"
            placeholder="loyalty_tier"
            disabled={editing !== null}
            {...register("name")}
            aria-invalid={errors.name !== undefined}
            aria-describedby="custom-name-hint"
          />
          <p id="custom-name-hint" className="text-xs text-muted-foreground">
            {editing === null
              ? "Lowercase letters, digits, and underscores. Never changes after creation."
              : "The name is immutable once created."}
          </p>
          {errors.name !== undefined && (
            <p role="alert" className="text-sm text-destructive">
              {errors.name.message}
            </p>
          )}
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="custom-type">Type</Label>
          <Select
            value={type}
            disabled={editing !== null}
            onValueChange={(value: CustomFieldType) => setValue("type", value)}
          >
            <SelectTrigger id="custom-type">
              <SelectValue placeholder="Choose a type" />
            </SelectTrigger>
            <SelectContent>
              {CUSTOM_FIELD_TYPES.map((option) => (
                <SelectItem key={option} value={option}>
                  {option}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {errors.type !== undefined && (
            <p role="alert" className="text-sm text-destructive">
              {errors.type.message}
            </p>
          )}
        </div>
        {type === "select" && (
          <div className="grid gap-1.5">
            <Label htmlFor="custom-options">Options (one per line)</Label>
            <Textarea
              id="custom-options"
              rows={4}
              placeholder={"Bronze\nSilver\nGold"}
              {...register("optionsText")}
              aria-invalid={errors.optionsText !== undefined}
            />
            {errors.optionsText !== undefined && (
              <p role="alert" className="text-sm text-destructive">
                {errors.optionsText.message}
              </p>
            )}
          </div>
        )}
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor="custom-required">Required</Label>
          <Switch
            id="custom-required"
            checked={watch("required")}
            onCheckedChange={(checked) => setValue("required", checked)}
          />
        </div>
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor="custom-list">Show in list</Label>
          <Switch
            id="custom-list"
            checked={watch("inListView")}
            onCheckedChange={(checked) => setValue("inListView", checked)}
          />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="custom-help">Help text (optional)</Label>
          <Textarea
            id="custom-help"
            rows={2}
            placeholder="Shown under the field on the form."
            {...register("helpText")}
            aria-invalid={errors.helpText !== undefined}
          />
          {errors.helpText !== undefined && (
            <p role="alert" className="text-sm text-destructive">
              {errors.helpText.message}
            </p>
          )}
        </div>
        <div className="flex justify-end gap-2">
          <Button type="submit" disabled={pending}>
            {pending ? "Saving…" : editing === null ? "Add field" : "Save changes"}
          </Button>
        </div>
      </div>
    </form>
  );
}
