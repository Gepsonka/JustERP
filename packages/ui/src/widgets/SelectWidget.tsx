import { type WidgetProps, needsValue } from "@justerp/engine";
import type { JSX } from "react";
import { ChoiceSelect } from "./ChoiceSelect.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

/**
 * Single select (`select`): Radix select with full keyboard support.
 * Choices come from `options.choices`.
 */
export function SelectWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <ChoiceSelect
          def={def}
          value={value}
          onChange={onChange}
          disabled={isLocked(def, props)}
          id={controlId}
          aria-required={needsValue(def)}
          aria-invalid={error !== undefined}
          aria-describedby={describedBy}
          className={errorClass(error)}
        />
      )}
    </FieldShell>
  );
}
