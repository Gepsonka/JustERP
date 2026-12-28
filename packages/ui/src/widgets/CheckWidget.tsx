import type { WidgetProps } from "@justerp/engine";
import type { JSX } from "react";
import { cn } from "../cn.js";
import { Checkbox } from "../components/ui/checkbox.js";
import { Switch } from "../components/ui/switch.js";
import { FieldShell, READ_ONLY_BOX_CLASSES, isReadOnly } from "./field.js";

/**
 * Boolean (`check`): Radix checkbox by default, Radix switch when
 * `options.variant` is `"switch"`. Both are keyboard-operable natively.
 */
export function CheckWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const readOnly = isReadOnly(def, props);
  // A box has no `readonly` of its own: it can be reached, and a click changes nothing.
  const change = (next: boolean): void => {
    if (!readOnly) onChange(next);
  };
  const checked = value === true;
  const asSwitch = def.options?.variant === "switch";
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <span className="flex h-9 items-center">
          {asSwitch ? (
            <Switch
              id={controlId}
              className={cn(
                error ? "[&>span]:bg-destructive" : null,
                readOnly && "cursor-default data-[state=checked]:bg-muted-foreground",
              )}
              checked={checked}
              required={def.required}
              aria-required={def.required}
              aria-invalid={error !== undefined}
              aria-describedby={describedBy}
              aria-readonly={readOnly}
              disabled={props.disabled}
              onCheckedChange={change}
            />
          ) : (
            <Checkbox
              id={controlId}
              checked={checked}
              required={def.required}
              aria-required={def.required}
              aria-invalid={error !== undefined}
              aria-describedby={describedBy}
              aria-readonly={readOnly}
              className={cn(readOnly && READ_ONLY_BOX_CLASSES)}
              disabled={props.disabled}
              onCheckedChange={(next) => change(next === true)}
            />
          )}
        </span>
      )}
    </FieldShell>
  );
}
