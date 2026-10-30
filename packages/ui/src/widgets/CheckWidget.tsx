import type { JSX } from "react";
import type { WidgetProps } from "@justerp/engine";
import { cn } from "../cn.js";
import { FieldShell, isLocked } from "./field.js";

/**
 * Boolean (`check`): native checkbox by default, `role="switch"` when
 * `options.variant` is `"switch"`. Both are keyboard-operable natively.
 */
export function CheckWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const checked = value === true;
  const asSwitch = def.options?.variant === "switch";
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <input
          id={controlId}
          type="checkbox"
          role={asSwitch ? "switch" : undefined}
          className={cn(
            "h-4 w-4 rounded-sm border border-input bg-card accent-primary",
            error ? "border-destructive" : null,
          )}
          checked={checked}
          required={def.required}
          aria-required={def.required}
          aria-invalid={error !== undefined}
          aria-describedby={describedBy}
          disabled={locked}
          onChange={(event) => onChange(event.target.checked)}
        />
      )}
    </FieldShell>
  );
}
