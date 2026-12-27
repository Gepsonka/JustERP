import { type WidgetProps, needsValue } from "@justerp/engine";
import type { JSX } from "react";
import { cn } from "../cn.js";
import { Textarea } from "../components/ui/textarea.js";
import { FieldShell, READ_ONLY_CLASSES, errorClass, isReadOnly } from "./field.js";

/** Long text (`text`, `long_text`): multi-line textarea. */
export function TextWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const readOnly = isReadOnly(def, props);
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
          disabled={props.disabled}
          readOnly={readOnly}
          className={cn(readOnly && READ_ONLY_CLASSES, errorClass(error))}
          onChange={(event) => onChange(event.target.value === "" ? null : event.target.value)}
        />
      )}
    </FieldShell>
  );
}
