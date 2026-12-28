import { type WidgetProps, choiceList, fieldLabel } from "@justerp/engine";
import type { JSX } from "react";
import { cn } from "../cn.js";
import { Checkbox } from "../components/ui/checkbox.js";
import { FieldShell, READ_ONLY_BOX_CLASSES, isReadOnly } from "./field.js";

function asStringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

/**
 * Multi-select (`multi_select`): checkbox group. Every option stays visible
 * and keyboard-operable without a popover, which suits the short ERP option
 * lists this field type carries.
 */
export function MultiSelectWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const readOnly = isReadOnly(def, props);
  const selected = asStringList(value);
  const toggle = (option: string, checked: boolean): void => {
    if (readOnly) return;
    onChange(checked ? [...selected, option] : selected.filter((item) => item !== option));
  };
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        // eslint-disable-next-line jsx-a11y/role-supports-aria-props -- the checkbox group is the field control and announces its error state
        <div
          role="group"
          aria-labelledby={controlId}
          aria-describedby={describedBy}
          aria-invalid={error !== undefined}
          className="flex w-full flex-col gap-1 rounded-md border border-input bg-card px-2 py-1"
        >
          <span id={controlId} className="sr-only">
            {fieldLabel(def)}
          </span>
          {choiceList(def).map((choice) => (
            <label key={choice.value} className="flex items-center gap-2 text-sm text-foreground">
              <Checkbox
                checked={selected.includes(choice.value)}
                aria-readonly={readOnly}
                className={cn(readOnly && READ_ONLY_BOX_CLASSES)}
                disabled={props.disabled}
                onCheckedChange={(next) => toggle(choice.value, next === true)}
              />
              {choice.label}
            </label>
          ))}
        </div>
      )}
    </FieldShell>
  );
}
