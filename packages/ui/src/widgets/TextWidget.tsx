import type { JSX } from "react";
import type { WidgetProps } from "@justerp/engine";
import { FieldShell, errorClass, isLocked } from "./field.js";
import { Textarea } from "../components/ui/textarea.js";

/** Long text (`text`, `long_text`): multi-line textarea. */
export function TextWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <Textarea
          id={controlId}
          rows={3}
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
