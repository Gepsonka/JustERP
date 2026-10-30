import type { JSX } from "react";
import type { WidgetProps } from "@justerp/engine";
import { cn } from "../cn.js";
import { FieldShell, isLocked } from "./field.js";
import { Checkbox } from "../components/ui/checkbox.js";
import { Switch } from "../components/ui/switch.js";

/**
 * Boolean (`check`): Radix checkbox by default, Radix switch when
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
        <span className="flex h-9 items-center">
          {asSwitch ? (
            <Switch
              id={controlId}
              className={cn(error ? "[&>span]:bg-destructive" : null)}
              checked={checked}
              required={def.required}
              aria-required={def.required}
              aria-invalid={error !== undefined}
              aria-describedby={describedBy}
              disabled={locked}
              onCheckedChange={(next) => onChange(next)}
            />
          ) : (
            <Checkbox
              id={controlId}
              checked={checked}
              required={def.required}
              aria-required={def.required}
              aria-invalid={error !== undefined}
              aria-describedby={describedBy}
              disabled={locked}
              onCheckedChange={(next) => onChange(next === true)}
            />
          )}
        </span>
      )}
    </FieldShell>
  );
}
