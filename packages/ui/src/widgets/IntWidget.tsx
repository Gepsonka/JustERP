import { parseDecimalInput, type WidgetProps, needsValue } from "@justerp/engine";
import type { JSX } from "react";
import { cn } from "../cn.js";
import { Input } from "../components/ui/input.js";
import { FieldShell, READ_ONLY_CLASSES, errorClass, isReadOnly } from "./field.js";
import { NumberNotice } from "./NumberNotice.js";
import { useNumberDraft } from "./useNumberDraft.js";

/** Format an integer with locale grouping for display. */
export function formatInt(value: number, locale?: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(value);
}

/** The integer in a stored value, `null` without one. */
export function toInteger(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return Math.trunc(value);
  if (typeof value === "string" && value.trim().length > 0) {
    const parsed = Number(value.replace(/[\s,]/g, ""));
    if (Number.isFinite(parsed)) return Math.trunc(parsed);
  }
  return null;
}

/** Typed digits as an integer. A separator can only split thousands here: `1.234` is 1234. */
export function parseTypedInt(text: string, locale?: string): number | null {
  const digits = text.trim().replace(/^([+-]?[1-9]\d{0,2})[.,](\d{3})$/, "$1$2");
  const parsed = parseDecimalInput(digits, locale);
  return parsed === null ? null : toInteger(parsed);
}

/**
 * Integer (`int`): text input with numeric keyboard; shows locale-grouped
 * digits with tabular figures when blurred, the raw value while editing.
 */
export function IntWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  const { def, value, onChange, error } = props;
  const readOnly = isReadOnly(def, props);
  const current = toInteger(value);
  const input = useNumberDraft({
    value: current,
    plain: current === null ? "" : String(current),
    formatted: current === null ? "" : formatInt(current, props.locale),
    parse: (text) => parseTypedInt(text, props.locale),
    onChange,
  });

  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <>
          <Input
            id={controlId}
            type="text"
            inputMode="numeric"
            value={input.text}
            placeholder={def.options?.placeholder ?? undefined}
            required={needsValue(def)}
            aria-required={needsValue(def)}
            aria-invalid={error !== undefined}
            aria-describedby={describedBy}
            disabled={props.disabled}
            readOnly={readOnly}
            className={cn(readOnly && READ_ONLY_CLASSES, errorClass(error))}
            // Nothing to edit: the text stays as it is read.
            onFocus={readOnly ? undefined : input.onFocus}
            onChange={(event) => input.onType(event.target.value)}
            onPaste={input.onPaste}
            onBlur={input.onBlur}
          />
          <NumberNotice text={input.notice} />
        </>
      )}
    </FieldShell>
  );
}
