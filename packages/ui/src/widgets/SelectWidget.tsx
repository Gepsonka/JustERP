import type { FieldChoice, WidgetProps } from "@justerp/engine";
import type { JSX } from "react";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "../components/ui/select.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

/** Normalize `options.choices` to `{ value, label }` pairs. */
export function choiceList(def: WidgetProps["def"]): { value: string; label: string }[] {
  const raw: FieldChoice[] = def.options?.choices ?? [];
  return raw.map((choice): { value: string; label: string } => {
    if (typeof choice === "string") return { value: choice, label: choice };
    return { value: choice.value, label: choice.label ?? choice.value };
  });
}

/**
 * Single select (`select`): Radix select with full keyboard support.
 * Choices come from `options.choices`.
 */
export function SelectWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const text = typeof value === "string" ? value : "";
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <Select
          value={text}
          required={def.required}
          disabled={locked}
          onValueChange={(next) => onChange(next.length > 0 ? next : null)}
        >
          <SelectTrigger
            id={controlId}
            aria-required={def.required}
            aria-invalid={error !== undefined}
            aria-describedby={describedBy}
            className={errorClass(error)}
          >
            <SelectValue placeholder="—" />
          </SelectTrigger>
          <SelectContent>
            {choiceList(def).map((choice) => (
              <SelectItem key={choice.value} value={choice.value}>
                {choice.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </FieldShell>
  );
}
