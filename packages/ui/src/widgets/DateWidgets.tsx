import type { JSX } from "react";
import type { WidgetProps } from "@justerp/engine";
import { FieldShell, controlClasses, isLocked } from "./field.js";

function asText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** Format an ISO date for read-only display in the caller's locale. */
export function formatDate(value: string, locale?: string): string {
  const parsed = new Date(`${value}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(parsed);
}

/** Format an ISO datetime for read-only display in the caller's locale. */
export function formatDateTime(value: string, locale?: string): string {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(parsed);
}

interface DateParts {
  type: "date" | "datetime-local" | "time";
  format: (value: string, locale?: string) => string;
}

/**
 * Shared editor for `date`, `datetime` and `time`: native pickers for editing
 * (full keyboard support built in), locale-formatted text when locked.
 */
export function DateTimeBase(
  props: WidgetProps & { locale?: string; parts: DateParts },
): JSX.Element {
  const { def, value, onChange, error } = props;
  // Read-only fields show locale-formatted text; a merely disabled picker
  // stays a (non-interactive) native control like the other widgets.
  const readonly = props.readOnly === true || def.read_only === true;
  const locked = isLocked(def, props);
  const text = asText(value);
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) =>
        locked && readonly ? (
          <output
            id={controlId}
            aria-describedby={describedBy}
            className="block min-h-8 text-sm text-foreground tabular-nums"
          >
            {text.length > 0 ? props.parts.format(text, props.locale) : "—"}
          </output>
        ) : (
          <input
            id={controlId}
            type={props.parts.type}
            className={controlClasses(error)}
            value={text}
            required={def.required}
            aria-required={def.required}
            aria-invalid={error !== undefined}
            aria-describedby={describedBy}
            disabled={props.disabled}
            onChange={(event) =>
              onChange(event.target.value.length > 0 ? event.target.value : null)
            }
          />
        )
      }
    </FieldShell>
  );
}

/** `date` field default (ISO `YYYY-MM-DD`). */
export function DateWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <DateTimeBase {...props} parts={{ type: "date", format: formatDate }} />;
}

/** `datetime` field default (ISO timestamp). */
export function DateTimeWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <DateTimeBase {...props} parts={{ type: "datetime-local", format: formatDateTime }} />;
}

/** `time` field default (ISO `HH:MM`). */
export function TimeWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <DateTimeBase {...props} parts={{ type: "time", format: (v) => v }} />;
}
