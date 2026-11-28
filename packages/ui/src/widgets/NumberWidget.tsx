import type { JSX } from "react";
import { useState } from "react";
import {
  currencyValueFractionDigits,
  decimalStringFromValue,
  formatCurrencyDecimal,
  formatDecimalString,
  formatPercentValue,
  parseDecimalInput,
  type WidgetProps,
} from "@justerp/engine";
import { FieldShell, errorClass, isLocked } from "./field.js";
import { Input } from "../components/ui/input.js";

export type NumberKind = "decimal" | "currency" | "percent" | "quantity";

function precisionOf(def: WidgetProps["def"]): number | undefined {
  const raw = def.options?.precision;
  return typeof raw === "number" && Number.isInteger(raw) && raw >= 0 ? raw : undefined;
}

function currencyOf(def: WidgetProps["def"]): string | undefined {
  const raw = def.options?.currency;
  return typeof raw === "string" && raw.length > 0 ? raw : undefined;
}

/**
 * Locale-aware display formatting with tabular figures, without float64.
 * Values are exact decimal strings (the API wire form for `numeric`, §20);
 * numbers still format for backwards compatibility with older fixtures.
 */
export function formatNumber(
  value: number | string,
  kind: NumberKind,
  def: WidgetProps["def"],
  locale?: string,
): string {
  const precision = precisionOf(def);
  const raw = typeof value === "number" ? decimalStringFromValue(value) : value;
  if (raw === null || raw.trim() === "") return "";
  if (kind === "currency") {
    const currency = currencyOf(def);
    if (currency !== undefined) {
      const places = precision ?? currencyValueFractionDigits(raw, currency, locale);
      return formatCurrencyDecimal(raw, currency, locale, places);
    }
  }
  if (kind === "percent") {
    return formatPercentValue(
      raw,
      locale,
      precision === undefined
        ? undefined
        : { minimumFractionDigits: precision, maximumFractionDigits: precision },
    );
  }
  return formatDecimalString(
    raw,
    locale,
    precision === undefined
      ? undefined
      : { minimumFractionDigits: precision, maximumFractionDigits: precision },
  );
}

/**
 * Exact decimal string for a widget value, or `null` when empty.
 * Strings pass through trimmed (preserving `"19.00"`); finite numbers
 * convert exactly for backwards compatibility. Never returns a float.
 *
 * @deprecated Prefer `decimalStringFromValue` from `@justerp/engine`.
 */
export function toFiniteNumber(value: unknown): string | null {
  return decimalStringFromValue(value);
}

/**
 * Shared editor for `decimal`, `currency`, `percent` and `quantity`: grouped
 * locale display when blurred, raw value while editing. Values are exact
 * decimal strings (the API wire form for `numeric`, §20 — never JS
 * floats): the blurred display groups per locale, editing shows the raw
 * string, and blur parses locale-aware back to an exact string (or `null`
 * when cleared). Currency uses the ISO code from `options.currency`;
 * percent appends a suffix without scaling (values are stored as entered,
 * e.g. `19` means 19%).
 */
export function NumberWidget(
  props: WidgetProps & { kind?: NumberKind; locale?: string },
): JSX.Element {
  const { def, value, onChange, error } = props;
  const kind = props.kind ?? "decimal";
  const locked = isLocked(def, props);
  // Keep raw strings (even malformed ones) so invalid input stays visible
  // and the schema can flag it; empty trims to `null` (cleared).
  const current =
    typeof value === "string"
      ? value.trim() === ""
        ? null
        : value.trim()
      : decimalStringFromValue(value);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const documentCurrency =
    typeof props.formValues?.["currency_code"] === "string"
      ? String(props.formValues["currency_code"])
      : undefined;
  const displayDef =
    kind === "currency" && currencyOf(def) === undefined && documentCurrency !== undefined
      ? { ...def, options: { ...def.options, currency: documentCurrency } }
      : def;

  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <Input
          id={controlId}
          type="text"
          inputMode="decimal"
          value={
            editing || draft !== null
              ? (draft ?? "")
              : current === null
                ? ""
                : formatNumber(current, kind, displayDef, props.locale)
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
            setDraft(current ?? "");
          }}
          onChange={(event) => {
            setDraft(event.target.value);
          }}
          onBlur={() => {
            setEditing(false);
            // Empty clears to `null`; malformed input echoes the raw text
            // so the schema can flag "Enter a valid number" (optional
            // fields would otherwise swallow `"abc"` as a clear).
            let parsed: string | null;
            if (draft === null) {
              parsed = current;
            } else if (draft.trim() === "") {
              parsed = null;
            } else {
              parsed = parseDecimalInput(draft, props.locale) ?? draft.trim();
            }
            setDraft(null);
            onChange(parsed);
          }}
        />
      )}
    </FieldShell>
  );
}

/** `decimal` field default. */
export function DecimalWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <NumberWidget {...props} kind="decimal" />;
}

/** `currency` field default: ISO code from `options.currency`. */
export function CurrencyWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <NumberWidget {...props} kind="currency" />;
}

/** `percent` field default: stored as entered, displayed with a `%` suffix. */
export function PercentWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <NumberWidget {...props} kind="percent" />;
}

/** `quantity` field default. */
export function QuantityWidget(props: WidgetProps & { locale?: string }): JSX.Element {
  return <NumberWidget {...props} kind="quantity" />;
}
