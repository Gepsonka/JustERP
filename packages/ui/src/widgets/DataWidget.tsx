import type { JSX } from "react";
import type { WidgetProps } from "@justerp/engine";
import { FieldShell, errorClass, isLocked } from "./field.js";
import { Input } from "../components/ui/input.js";

/** Short text (`data`): single-line input. */
export function DataWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <Input
          id={controlId}
          type="text"
          value={typeof value === "string" ? value : ""}
          placeholder={
            def.options?.placeholder !== undefined ? String(def.options.placeholder) : undefined
          }
          required={def.required}
          aria-required={def.required}
          aria-invalid={error !== undefined}
          aria-describedby={describedBy}
          disabled={locked}
          readOnly={props.readOnly}
          className={errorClass(error)}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </FieldShell>
  );
}
