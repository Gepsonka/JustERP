import { type WidgetProps, choiceLabel, needsValue } from "@justerp/engine";
import type { JSX } from "react";
import { ChoiceSelect } from "./ChoiceSelect.js";
import { FieldShell, errorClass, isReadOnly } from "./field.js";
import { ReadOnlyField } from "./ReadOnlyField.js";

/**
 * Single select (`select`): Radix select with full keyboard support.
 * Choices come from `options.choices`.
 */
export function SelectWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) =>
        isReadOnly(def, props) ? (
          <ReadOnlyField
            id={controlId}
            describedBy={describedBy}
            text={typeof value === "string" ? choiceLabel(def, value) : ""}
            invalid={error !== undefined}
          />
        ) : (
          <ChoiceSelect
            def={def}
            value={value}
            onChange={onChange}
            disabled={props.disabled}
            id={controlId}
            aria-required={needsValue(def)}
            aria-invalid={error !== undefined}
            aria-describedby={describedBy}
            className={errorClass(error)}
          />
        )
      }
    </FieldShell>
  );
}
