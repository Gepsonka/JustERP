import { useI18n, type CustomFieldDefault as DefaultValue } from "@justerp/engine";
import {
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Textarea,
} from "@justerp/ui";
import type { JSX } from "react";

/** The select's entry for "no default": a Radix item needs a value. */
const NONE = "__none__";
const WHOLE = /^-?\d+$/;
const NUMBER = /^-?\d+([.,]\d+)?$/;

/** What the form's text stands for; `null` for no default. */
export function defaultFromText(type: string, text: string): DefaultValue | null {
  if (text === "") return null;
  if (type === "check") return text === "true";
  if (type === "int" && Number.isSafeInteger(Number(text))) return Number(text);
  // A decimal goes as text, or a float would round it.
  if (type === "decimal") return text.trim().replace(",", ".");
  return text;
}

/** The catalog key that says why `text` cannot be the default, or null. */
export function defaultProblem(type: string, text: string, choices: string[]): string | null {
  if (text === "") return null;
  if (type === "int" && !WHOLE.test(text.trim())) return "custom.fields.default_whole";
  if (type === "decimal" && !NUMBER.test(text.trim())) return "custom.fields.default_number";
  if (type === "select" && !choices.includes(text)) return "custom.fields.default_not_a_choice";
  return null;
}

export interface DefaultInputProps {
  type: string;
  /** The choices of a select field, as they are typed now. */
  choices: string[];
  value: string;
  onChange: (value: string) => void;
  error: string | undefined;
}

/** The default of a custom field, with the control its type asks for. */
export function DefaultInput({
  type,
  choices,
  value,
  onChange,
  error,
}: DefaultInputProps): JSX.Element {
  const { t } = useI18n();
  const described = error === undefined ? "custom-default-hint" : "custom-default-error";
  const shared = {
    id: "custom-default",
    "aria-invalid": error !== undefined,
    "aria-describedby": `custom-default-hint ${described}`,
  };
  const picks =
    type === "check"
      ? [
          { value: "true", label: t("custom.fields.default_yes") },
          { value: "false", label: t("custom.fields.default_no") },
        ]
      : type === "select"
        ? // One that is no choice any more stays in sight until it is changed.
          [...new Set(value === "" ? choices : [...choices, value])].map((choice) => ({
            value: choice,
            label: choice,
          }))
        : null;
  return (
    <div className="grid gap-1.5">
      <Label htmlFor="custom-default">{t("custom.fields.default")}</Label>
      {picks !== null ? (
        <Select
          value={value === "" ? NONE : value}
          onValueChange={(next) => onChange(next === NONE ? "" : next)}
        >
          <SelectTrigger {...shared}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>{t("custom.fields.default_none")}</SelectItem>
            {picks.map((pick) => (
              <SelectItem key={pick.value} value={pick.value}>
                {pick.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : type === "text" ? (
        <Textarea {...shared} rows={2} value={value} onChange={(e) => onChange(e.target.value)} />
      ) : (
        <Input
          {...shared}
          type={type === "date" ? "date" : "text"}
          inputMode={type === "int" ? "numeric" : type === "decimal" ? "decimal" : undefined}
          autoComplete="off"
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      <p id="custom-default-hint" className="text-xs text-muted-foreground">
        {t("custom.fields.default_hint")}
      </p>
      {error !== undefined && (
        <p id="custom-default-error" role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
