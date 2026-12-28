import type { WidgetProps } from "@justerp/engine";
import type { JSX } from "react";
import { FieldShell } from "./field.js";
import { ReadOnlyField } from "./ReadOnlyField.js";

function displayText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
    return String(value);
  }
}

/**
 * Read-only display for `computed` fields. The value is produced by the
 * engine (Python or SQL expression), so the widget never edits: it renders
 * text as-is and stringifies anything else.
 */
export function ComputedWidget(props: WidgetProps): JSX.Element {
  const { def, value, error } = props;
  const text = displayText(value);
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <ReadOnlyField
          id={controlId}
          describedBy={describedBy}
          text={text}
          invalid={error !== undefined}
          rows={text.includes("\n") ? 3 : undefined}
          className="tabular-nums"
        />
      )}
    </FieldShell>
  );
}
