import type { JSX } from "react";
import type { WidgetProps } from "@justerp/engine";
import { fieldLabel } from "@justerp/engine";
import { FieldShell, isLocked } from "./field.js";
import { choiceList } from "./SelectWidget.js";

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
  const locked = isLocked(def, props);
  const selected = asStringList(value);
  const toggle = (option: string, checked: boolean): void => {
    onChange(checked ? [...selected, option] : selected.filter((item) => item !== option));
  };
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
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
              <input
                type="checkbox"
                className="h-4 w-4 rounded-sm border-input accent-primary"
                checked={selected.includes(choice.value)}
                disabled={locked}
                onChange={(event) => toggle(choice.value, event.target.checked)}
              />
              {choice.label}
            </label>
          ))}
        </div>
      )}
    </FieldShell>
  );
}
