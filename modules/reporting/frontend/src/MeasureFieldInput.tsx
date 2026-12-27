/**
 * The field a measure works on (issue #539): offers the numbers of the record
 * type, and says of an amount whether the report adds it up per currency, or
 * whether the documents store it in the company's currency.
 */
import { fieldLabel, useI18n, type FieldDef } from "@justerp/engine";
import { Input } from "@justerp/ui";
import { useEffect, useId, useState, type JSX } from "react";
import { apiFetch } from "./reportingApi.js";

const NUMBERS = ["int", "decimal", "currency", "percent", "quantity"];

/** What is said of a field's currency, if it holds amounts. */
export function currencyKind(field: FieldDef): "company" | "per_row" | "unknown" | null {
  const options = field.options;
  if (options?.company_currency === true) return "company";
  if (typeof options?.currency_field === "string") return "per_row";
  return field.type === "currency" ? "unknown" : null;
}

/** The numbers of `entity`; none while its name is incomplete or not readable. */
function useNumberFields(entity: string): FieldDef[] {
  const [found, setFound] = useState<{ entity: string; fields: FieldDef[] } | null>(null);
  const complete = /^\w+\.\w+$/.test(entity);
  useEffect(() => {
    if (!complete) return;
    const controller = new AbortController();
    // Not for every letter of the name.
    const timer = setTimeout(() => {
      apiFetch(`/api/v1/meta/${entity}`, { signal: controller.signal })
        .then(async (response) => {
          if (!response.ok) return;
          const { fields } = (await response.json()) as { fields?: FieldDef[] };
          setFound({
            entity,
            fields: (fields ?? []).filter((item) => NUMBERS.includes(item.type)),
          });
        })
        .catch(() => undefined);
    }, 300);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [entity, complete]);
  return found?.entity === entity ? found.fields : [];
}

export function MeasureFieldInput({
  entity,
  value,
  onChange,
}: {
  entity: string;
  value: string;
  onChange: (value: string) => void;
}): JSX.Element {
  const { t } = useI18n();
  const id = useId();
  const fields = useNumberFields(entity);
  const described = (field: FieldDef): string => {
    const kind = currencyKind(field);
    const label = fieldLabel(field);
    return kind === null ? label : `${label} (${t(`reporting.currency.${kind}`)})`;
  };
  const chosen = fields.find((field) => field.name === value.trim());
  return (
    <div className="flex-1 space-y-1">
      <Input
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={t("reporting.builder.measure_field")}
        aria-label={t("reporting.builder.measure_field")}
        aria-describedby={chosen === undefined ? undefined : `${id}-chosen`}
        list={`${id}-fields`}
      />
      <datalist id={`${id}-fields`}>
        {fields.map((field) => (
          <option key={field.name} value={field.name}>
            {described(field)}
          </option>
        ))}
      </datalist>
      {chosen !== undefined && (
        <p id={`${id}-chosen`} className="text-sm text-muted-foreground">
          {described(chosen)}
        </p>
      )}
    </div>
  );
}
