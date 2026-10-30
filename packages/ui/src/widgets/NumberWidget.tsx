import type { JSX } from "react";
import { useState } from "react";
import type { WidgetProps } from "@justerp/engine";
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

/** Locale-aware display formatting with tabular figures. */
export function formatNumber(
  value: number,
  kind: NumberKind,
  def: WidgetProps["def"],
  locale?: string,
): string {
  const precision = precisionOf(def);
  if (kind === "currency") {
    const currency = currencyOf(def);
    if (currency !== undefined) {
      return new Intl.NumberFormat(locale, {
        style: "currency",
        currency,
        minimumFractionDigits: precision ?? 2,
        maximumFractionDigits: precision ?? 2,
      }).format(value);
    }
  }
  if (kind === "percent") {
    const formatted = new Intl.NumberFormat(locale, {
      minimumFractionDigits: precision ?? 2,
      maximumFractionDigits: precision ?? 2,
    }).format(value);
    return `${formatted} %`;
  }
  return new Intl.NumberFormat(locale, {
    minimumFractionDigits: precision,
    maximumFractionDigits: precision,
  }).format(value);
}

export function toFiniteNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim().length > 0) {
    const parsed = Number(value.replace(/[\s,]/g, ""));
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

/**
 * Shared editor for `decimal`, `currency`, `percent` and `quantity`: grouped
 * locale display when blurred, raw value while editing. Currency uses the
 * ISO code from `options.currency`; percent appends a suffix without scaling
 * (values are stored as entered, e.g. `19` means 19%).
 */
export function NumberWidget(
  props: WidgetProps & { kind?: NumberKind; locale?: string },
): JSX.Element {
  const { def, value, onChange, error } = props;
  const kind = props.kind ?? "decimal";
  const locked = isLocked(def, props);
  const current = toFiniteNumber(value);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);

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
                : formatNumber(current, kind, def, props.locale)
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
            const parsed = draft === null ? current : toFiniteNumber(draft);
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
