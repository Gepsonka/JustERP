import type { WidgetProps } from "@justerp/engine";
import type { JSX } from "react";
import { FieldShell } from "./field.js";

function displayText(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value.length > 0 ? value : "—";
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
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <output
          id={controlId}
          aria-describedby={describedBy}
          className="block min-h-8 w-full rounded-md border border-input bg-muted px-2 py-1 text-sm text-foreground tabular-nums"
        >
          {displayText(value)}
        </output>
      )}
    </FieldShell>
  );
}
