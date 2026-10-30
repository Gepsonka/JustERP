import type { JSX } from "react";
import type { WidgetProps } from "@justerp/engine";
import { cn } from "../cn.js";
import { FieldShell, isLocked } from "./field.js";

/** Long text (`text`, `long_text`): multi-line textarea. */
export function TextWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <textarea
          id={controlId}
          rows={3}
          className={cn(
            "min-h-16 w-full rounded-md border border-input bg-card px-2 py-1 text-sm text-foreground",
            error ? "border-destructive" : null,
          )}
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
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </FieldShell>
  );
}
