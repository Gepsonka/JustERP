import type { JSX } from "react";
import type { FieldChoice, WidgetProps } from "@justerp/engine";
import { FieldShell, controlClasses, isLocked } from "./field.js";

/** Normalize `options.choices` to `{ value, label }` pairs. */
export function choiceList(def: WidgetProps["def"]): { value: string; label: string }[] {
  const raw: FieldChoice[] = def.options?.choices ?? [];
  return raw.map((choice): { value: string; label: string } => {
    if (typeof choice === "string") return { value: choice, label: choice };
    return { value: choice.value, label: choice.label ?? choice.value };
  });
}

/**
 * Single select (`select`): native select with full keyboard support.
 * Choices come from `options.choices`.
 */
export function SelectWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const text = typeof value === "string" ? value : "";
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <select
          id={controlId}
          className={controlClasses(error)}
          value={text}
          required={def.required}
          aria-required={def.required}
          aria-invalid={error !== undefined}
          aria-describedby={describedBy}
          disabled={locked}
          onChange={(event) => onChange(event.target.value.length > 0 ? event.target.value : null)}
        >
          <option value="">—</option>
          {choiceList(def).map((choice) => (
            <option key={choice.value} value={choice.value}>
              {choice.label}
            </option>
          ))}
        </select>
      )}
    </FieldShell>
  );
}
