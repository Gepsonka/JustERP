import { type WidgetProps, needsValue } from "@justerp/engine";
import type { JSX } from "react";
import { Textarea } from "../components/ui/textarea.js";
import { FieldShell, errorClass, isLocked } from "./field.js";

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
