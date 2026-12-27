import {
  currencyValueFractionDigits,
  decimalEditText,
  decimalStringFromValue,
  formatCurrencyDecimal,
  formatDecimalString,
  formatPercentValue,
  parseDecimalInput,
  unitPriceFractionDigits,
  type WidgetProps,
  needsValue,
} from "@justerp/engine";
import type { JSX } from "react";
import { cn } from "../cn.js";
import { Input } from "../components/ui/input.js";
import { FieldShell, READ_ONLY_CLASSES, errorClass, isReadOnly } from "./field.js";
import { NumberNotice } from "./NumberNotice.js";
import { useDecimalExplanation, useNumberDraft } from "./useNumberDraft.js";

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
  // Half typed ("19.") or not a number at all: shown as it is, for the schema to flag.
  if (decimalStringFromValue(raw) === null) return raw;
  if (kind === "currency") {
    const currency = currencyOf(def);
    if (currency !== undefined) {
      const digits =
        def.options?.unit_price === true ? unitPriceFractionDigits : currencyValueFractionDigits;
      const places = precision ?? digits(raw, currency, locale);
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
 * Typed text as an exact decimal: empty clears to `null`, malformed input
 * echoes the raw text so the schema can flag "Enter a valid number"
 * (optional fields would otherwise swallow `"abc"` as a clear).
 */
export function parseTypedDecimal(text: string, locale?: string): string | null {
  if (text.trim() === "") return null;
  return parseDecimalInput(text, locale) ?? text.trim();
}

/**
 * Shared editor for `decimal`, `currency`, `percent` and `quantity`: grouped
 * locale display when blurred, the plain number while editing. Values are exact
 * decimal strings (the API wire form for `numeric`, §20 — never JS
 * floats): the blurred display groups per locale, editing shows the number
 * with the language's decimal sign, and typing parses locale-aware back to an exact string (or `null`
 * when cleared). Currency uses the ISO code from `options.currency`;
 * percent appends a suffix without scaling (values are stored as entered,
 * e.g. `19` means 19%).
 */
export function NumberWidget(
  props: WidgetProps & { kind?: NumberKind; locale?: string },
): JSX.Element {
  const { def, value, onChange, error } = props;
  const kind = props.kind ?? "decimal";
  const readOnly = isReadOnly(def, props);
  // Keep raw strings (even malformed ones) so invalid input stays visible
  // and the schema can flag it; empty trims to `null` (cleared).
  const current =
    typeof value === "string"
      ? value.trim() === ""
        ? null
        : value.trim()
      : decimalStringFromValue(value);
  const documentCurrency =
    typeof props.formValues?.currency_code === "string"
      ? props.formValues.currency_code
      : undefined;
  const displayDef =
    kind === "currency" && currencyOf(def) === undefined && documentCurrency !== undefined
      ? { ...def, options: { ...def.options, currency: documentCurrency } }
      : def;
  const input = useNumberDraft({
    value: current,
    plain: current === null ? "" : decimalEditText(current, props.locale),
    formatted: current === null ? "" : formatNumber(current, kind, displayDef, props.locale),
    parse: (text) => parseTypedDecimal(text, props.locale),
    explain: useDecimalExplanation(props.locale),
    onChange,
  });

  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <>
          <Input
            id={controlId}
            type="text"
            inputMode="decimal"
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
            onPaste={input.onPaste}
            onChange={(event) => input.onType(event.target.value)}
            onBlur={input.onBlur}
          />
          <NumberNotice text={input.notice} />
        </>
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
