import { zodResolver } from "@hookform/resolvers/zod";
import {
  ApiError,
  decimalEditText,
  useI18n,
  type CustomField,
  type CustomFieldDefault,
  type CustomFieldPatch,
} from "@justerp/engine";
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
import { useEffect, useRef, useState, type ChangeEvent, type JSX } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { DefaultInput, defaultFromText, defaultProblem } from "./CustomFieldDefault.js";
import { OldValuesNotice } from "./OldValuesNotice.js";
import { comeBack, useOldValues } from "./useOldValues.js";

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

interface FormValues {
  label: string;
  name: string;
  /** One of `CUSTOM_FIELD_TYPES`; a field from a configuration file may have another. */
  type: string;
  optionsText: string;
  required: boolean;
  inListView: boolean;
  helpText: string;
  /** The default as typed; empty for none. */
  defaultText: string;
  /** Null until the user decides: then it depends on the values that come back. */
  personalData: boolean | null;
}

/** A stored default as the text the person types, with their decimal sign. */
function defaultText(field: CustomField | null, language: string): string {
  const text = String(field?.default ?? "");
  return field?.type === "decimal" ? decimalEditText(text, language) : text;
}

function initialValues(editing: CustomField | null, language: string): FormValues {
  return {
    label: editing?.label ?? "",
    name: editing?.name ?? "",
    type: editing?.type ?? "data",
    optionsText: editing?.options?.join("\n") ?? "",
    required: editing?.required ?? false,
    inListView: editing?.in_list_view ?? true,
    helpText: editing?.help_text ?? "",
    defaultText: defaultText(editing, language),
    personalData: editing?.personal_data ?? null,
  };
}

export interface CustomFieldSubmit {
  label: string;
  name: string;
  type: string;
  options: string[] | null;
  required: boolean;
  in_list_view: boolean;
  help_text: string | null;
  default: CustomFieldDefault | null;
  /** Left out, the server decides by the values that come back. */
  personal_data?: boolean;
}

/**
 * Only what the user changed. The API leaves everything else as it is stored,
 * also what this form does not show.
 */
function changes(values: FormValues, before: FormValues, field: CustomFieldSubmit) {
  const patch: CustomFieldPatch = {};
  if (values.label !== before.label) patch.label = field.label;
  if (values.optionsText !== before.optionsText) patch.options = field.options;
  if (values.required !== before.required) patch.required = field.required;
  if (values.inListView !== before.inListView) patch.in_list_view = field.in_list_view;
  // Empty takes the text away; null would mean "not changed".
  if (values.helpText !== before.helpText) patch.help_text = field.help_text ?? "";
  // Null takes the default away: what did not change is left out.
  if (values.defaultText !== before.defaultText) patch.default = field.default;
  if (values.personalData !== null && values.personalData !== before.personalData) {
    patch.personal_data = values.personalData;
  }
  return patch;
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
  entity: string;
  /** A field of rows: it has no list to be shown in. */
  ofRows?: boolean;
  /** Field being edited, or null when adding. Type and name are immutable. */
  editing: CustomField | null;
  pending: boolean;
  // Sync and async submit handlers are both accepted; the form awaits neither.
  // eslint-disable-next-line @typescript-eslint/no-invalid-void-type -- `void` keeps `() => void` handlers assignable alongside promise-returning ones
  onSubmit: (values: CustomFieldSubmit, changed: CustomFieldPatch) => void | Promise<unknown>;
}

/**
 * Add/edit form for one tenant custom field (#13). The name derives from
 * the label but stays editable; server field errors land on the matching
 * control through `setError` in the parent via the returned form handle.
 */
export function CustomFieldForm({
  entity,
  ofRows = false,
  editing,
  pending,
  onSubmit,
}: CustomFieldFormProps): JSX.Element {
  const { t, language } = useI18n();
  const before = initialValues(editing, language);
  // A configuration file allows more than this form. What it set may stay.
  const kept = (value: string, stored: string): boolean => editing !== null && value === stored;
  const fieldShape = z.object({
    label: z
      .string()
      .trim()
      .min(1, t("custom.fields.label_required"))
      .refine(
        (value) => value.length <= 120 || kept(value, before.label.trim()),
        t("custom.fields.label_max"),
      ),
    name:
      editing !== null
        ? z.string()
        : z
            .string()
            .trim()
            .min(2, t("custom.fields.name_min"))
            .max(41, t("custom.fields.name_max"))
            .regex(NAME_PATTERN, t("custom.fields.name_pattern")),
    type: editing !== null ? z.string() : z.enum(CUSTOM_FIELD_TYPES),
    optionsText: z.string(),
    required: z.boolean(),
    inListView: z.boolean(),
    helpText: z
      .string()
      .refine(
        (value) => value.length <= 500 || kept(value, before.helpText),
        t("custom.fields.help_max"),
      ),
    personalData: z.boolean().nullable(),
    defaultText: z.string(),
  });
  const formSchema = fieldShape.superRefine((values, context) => {
    if (kept(values.defaultText, before.defaultText) && values.optionsText === before.optionsText) {
      return;
    }
    const problem = defaultProblem(
      values.type,
      values.defaultText,
      optionsFromText(values.optionsText),
    );
    if (problem !== null) {
      context.addIssue({ code: "custom", path: ["defaultText"], message: t(problem) });
    }
  });
  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: before,
  });
  const {
    register,
    handleSubmit,
    setValue,
    getValues,
    setError,
    clearErrors,
    watch,
    reset,
    formState: { errors },
  } = form;
  const label = watch("label");
  const name = watch("name");
  const type = watch("type");
  const old = useOldValues(entity, editing === null && NAME_PATTERN.test(name) ? name : null);
  const bringsPersonalData = old !== null && old.personal_data && comeBack(old, type);
  // Orders made from a quotation and the like fill no field of yours.
  const warnsNoDefault = ofRows && watch("required") && watch("defaultText") === "";

  // The name follows the label until somebody types one: it is permanent once saved.
  const nameTyped = useRef(false);
  useEffect(() => {
    if (editing !== null || nameTyped.current) return;
    setValue("name", deriveFieldName(label), { shouldValidate: getValues("name") !== "" });
  }, [label, editing, getValues, setValue]);

  // Reset when switching between add and edit targets.
  useEffect(() => {
    nameTyped.current = false;
    reset(initialValues(editing, language));
  }, [editing, language, reset]);

  const [serverError, setServerError] = useState<string | null>(null);

  // The default's control is not registered with the form, which would focus it itself.
  const focusDefault = (): void => document.getElementById("custom-default")?.focus();

  async function submit(values: FormValues): Promise<void> {
    const options = values.type === "select" ? optionsFromText(values.optionsText) : null;
    setServerError(null);
    const field: CustomFieldSubmit = {
      label: values.label.trim(),
      name: values.name.trim(),
      type: values.type,
      options,
      required: values.required,
      in_list_view: values.inListView,
      help_text: values.helpText.trim() === "" ? null : values.helpText.trim(),
      default: defaultFromText(values.type, values.defaultText),
      ...(values.personalData !== null && { personal_data: values.personalData }),
    };
    await onSubmit(field, changes(values, before, field));
  }

  /** Map API `errors: [{ field, message }]` onto the matching control. */
  function submitWithServerErrors(event: React.SyntheticEvent): void {
    event.preventDefault();
    const refused = handleSubmit(submit, (invalid) => {
      // The form focuses the first of its own fields with an error after this.
      if (invalid.defaultText) focusDefault();
    });
    void refused().catch((caught: unknown) => {
      if (!(caught instanceof ApiError)) {
        setServerError(
          caught instanceof Error && caught.message !== ""
            ? caught.message
            : t("custom.fields.save_failed"),
        );
        return;
      }
      let mapped = false;
      for (const item of caught.fieldErrors) {
        if (item.field === "name") setError("name", { message: item.message });
        else if (item.field === "label") setError("label", { message: item.message });
        else if (item.field === "options") setError("optionsText", { message: item.message });
        else if (item.field === "type") setError("type", { message: item.message });
        else if (item.field === "help_text") setError("helpText", { message: item.message });
        else if (item.field === "default") {
          setError("defaultText", { message: item.message });
          focusDefault();
        } else continue;
        mapped = true;
      }
      // Non-field failures (and validation errors without a field) surface
      // as a form-level alert; field failures stay on their controls.
      if (!mapped) setServerError(caught.message);
    });
  }

  return (
    <form
      aria-label={editing === null ? t("custom.fields.add_label") : t("custom.fields.edit_label")}
      onSubmit={submitWithServerErrors}
    >
      <div className="grid gap-4">
        {serverError !== null && (
          <p role="alert" className="text-sm text-destructive">
            {serverError}
          </p>
        )}
        <div className="grid gap-1.5">
          <Label htmlFor="custom-label">{t("custom.fields.label")}</Label>
          <Input
            id="custom-label"
            autoComplete="off"
            placeholder={t("custom.fields.label_placeholder")}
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
          <Label htmlFor="custom-name">{t("custom.fields.name")}</Label>
          <Input
            id="custom-name"
            autoComplete="off"
            placeholder={t("custom.fields.name_placeholder")}
            disabled={editing !== null}
            {...register("name", {
              onChange: (event: ChangeEvent<HTMLInputElement>) => {
                // Emptied, it follows the label again.
                nameTyped.current = event.target.value !== "";
              },
            })}
            aria-invalid={errors.name !== undefined}
            aria-describedby="custom-name-hint"
          />
          <p id="custom-name-hint" className="text-xs text-muted-foreground">
            {editing === null
              ? t("custom.fields.name_hint_add")
              : t("custom.fields.name_hint_edit")}
          </p>
          {errors.name !== undefined && (
            <p role="alert" className="text-sm text-destructive">
              {errors.name.message}
            </p>
          )}
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="custom-type">{t("custom.fields.type")}</Label>
          <Select
            value={type}
            disabled={editing !== null}
            onValueChange={(value) => {
              setValue("type", value);
              setValue("defaultText", "");
              clearErrors(["type", "defaultText"]);
            }}
          >
            <SelectTrigger id="custom-type">
              <SelectValue placeholder={t("custom.fields.type_placeholder")} />
            </SelectTrigger>
            <SelectContent>
              {[...new Set<string>([...CUSTOM_FIELD_TYPES, before.type])].map((option) => (
                <SelectItem key={option} value={option}>
                  {option}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {/* A refused type is a matter of old values: one message says both. */}
          <OldValuesNotice
            entity={entity}
            ofRows={ofRows}
            old={old}
            type={type}
            error={errors.type?.message}
            onCleared={() => clearErrors("type")}
          />
        </div>
        {type === "select" && (
          <div className="grid gap-1.5">
            <Label htmlFor="custom-options">{t("custom.fields.options")}</Label>
            <Textarea
              id="custom-options"
              rows={4}
              placeholder={t("custom.fields.options_placeholder")}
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
        {(CUSTOM_FIELD_TYPES as readonly string[]).includes(type) && (
          <DefaultInput
            type={type}
            choices={optionsFromText(watch("optionsText"))}
            value={watch("defaultText")}
            onChange={(value) => {
              setValue("defaultText", value);
              clearErrors("defaultText");
            }}
            error={errors.defaultText?.message}
          />
        )}
        <div className="grid gap-1.5">
          <div className="flex items-center justify-between gap-2">
            <Label htmlFor="custom-required">{t("custom.fields.required")}</Label>
            <Switch
              id="custom-required"
              aria-describedby={warnsNoDefault ? "custom-required-warning" : undefined}
              checked={watch("required")}
              onCheckedChange={(checked) => setValue("required", checked)}
            />
          </div>
          {warnsNoDefault && (
            <p
              id="custom-required-warning"
              role="status"
              className="rounded-md bg-warning-soft px-3 py-2 text-sm text-warning-soft-foreground"
            >
              {t("custom.fields.required_no_default_rows")}
            </p>
          )}
        </div>
        {!ofRows && (
          <div className="flex items-center justify-between gap-2">
            <Label htmlFor="custom-list">{t("custom.fields.in_list")}</Label>
            <Switch
              id="custom-list"
              checked={watch("inListView")}
              onCheckedChange={(checked) => setValue("inListView", checked)}
            />
          </div>
        )}
        <div className="grid gap-1.5">
          <div className="flex items-center justify-between gap-2">
            <Label htmlFor="custom-personal">{t("custom.fields.personal_data")}</Label>
            <Switch
              id="custom-personal"
              checked={watch("personalData") ?? bringsPersonalData}
              onCheckedChange={(checked) => setValue("personalData", checked)}
              aria-describedby="custom-personal-hint"
            />
          </div>
          <p id="custom-personal-hint" className="text-xs text-muted-foreground">
            {t("custom.fields.personal_data_hint")}
          </p>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="custom-help">{t("custom.fields.help")}</Label>
          <Textarea
            id="custom-help"
            rows={2}
            {...register("helpText")}
            aria-invalid={errors.helpText !== undefined}
            aria-describedby={
              errors.helpText === undefined
                ? "custom-help-hint"
                : "custom-help-hint custom-help-error"
            }
          />
          <p id="custom-help-hint" className="text-xs text-muted-foreground">
            {t("custom.fields.help_hint")}
          </p>
          {errors.helpText !== undefined && (
            <p id="custom-help-error" role="alert" className="text-sm text-destructive">
              {errors.helpText.message}
            </p>
          )}
        </div>
        <div className="flex justify-end gap-2">
          <Button type="submit" disabled={pending}>
            {pending
              ? t("access.common.saving")
              : editing === null
                ? t("custom.fields.add")
                : t("custom.fields.save")}
          </Button>
        </div>
      </div>
    </form>
  );
}
