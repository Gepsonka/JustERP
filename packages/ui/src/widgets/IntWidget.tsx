import type { JSX } from "react";
import { useState } from "react";
import type { WidgetProps } from "@justerp/engine";
import { FieldShell, errorClass, isLocked } from "./field.js";
import { Input } from "../components/ui/input.js";

/** Format an integer with locale grouping for display. */
export function formatInt(value: number, locale?: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(value);
}

function toNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return Math.trunc(value);
  if (typeof value === "string" && value.trim().length > 0) {
    const parsed = Number(value.replace(/[\s,]/g, ""));
    if (Number.isFinite(parsed)) return Math.trunc(parsed);
  }
  return null;
}

/**
 * Integer (`int`): text input with numeric keyboard; shows locale-grouped
 * digits with tabular figures when blurred, the raw value while editing.
 */
export function IntWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const current = toNumber(value);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);

  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <Input
          id={controlId}
          type="text"
          inputMode="numeric"
          value={
            editing || draft !== null
              ? (draft ?? "")
              : current === null
                ? ""
                : formatInt(current, props.locale)
          }
          placeholder={
            def.options?.placeholder !== undefined ? String(def.options.placeholder) : undefined
          }
          required={def.required}
          aria-required={def.required}
          aria-invalid={error !== undefined}
          aria-describedby={describedBy}
          disabled={locked}
          readOnly={props.readOnly}
          className={errorClass(error)}
          onFocus={() => {
            setEditing(true);
            setDraft(current === null ? "" : String(current));
          }}
          onChange={(event) => {
            setDraft(event.target.value);
          }}
          onBlur={() => {
            setEditing(false);
            const parsed = draft === null ? current : toNumber(draft);
            setDraft(null);
            onChange(parsed);
          }}
        />
      )}
    </FieldShell>
  );
}
