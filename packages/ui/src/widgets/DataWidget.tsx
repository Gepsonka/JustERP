import { type WidgetProps, needsValue } from "@justerp/engine";
import type { JSX } from "react";
import { Input } from "../components/ui/input.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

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
          placeholder={def.options?.placeholder ?? undefined}
          required={needsValue(def)}
          aria-required={needsValue(def)}
          aria-invalid={error !== undefined}
          aria-describedby={describedBy}
          disabled={locked}
          readOnly={props.readOnly}
          className={errorClass(error)}
          onChange={(event) => onChange(event.target.value === "" ? null : event.target.value)}
        />
      )}
    </FieldShell>
  );
}
