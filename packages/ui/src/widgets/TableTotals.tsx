import { type FieldDef, fieldLabel } from "@justerp/engine";
import type { JSX } from "react";
import { useUiText } from "../text.js";
import { formatFieldValue } from "./field-display.js";

export interface TableTotalsProps {
  /** Amount fields of the parent document, in form order. */
  totals: FieldDef[];
  values: Record<string, unknown>;
  currency?: string;
  locale?: string;
  /** The rows changed since the server computed these amounts. */
  stale: boolean;
}

/**
 * The document's amounts next to its rows, so nobody has to scroll to a
 * later section. The server computes them, so edited rows say that the
 * figures follow on save instead of showing a guess.
 */
export function TableTotals({
  totals,
  values,
  currency,
  locale,
  stale,
}: TableTotalsProps): JSX.Element | null {
  const { t } = useUiText();
  if (totals.length === 0) return null;
  const options = {
    yes: "",
    no: "",
    ...(locale === undefined ? {} : { locale }),
    ...(currency === undefined ? {} : { currency }),
  };
  return (
    <section
      aria-label={t("ui.table.totals")}
      className="rounded-md bg-muted p-3 text-sm md:min-w-72 md:self-end"
    >
      <dl className="flex flex-col gap-1">
        {totals.map((field) => {
          const amount = formatFieldValue(field, values[field.name], options);
          return (
            <div
              key={field.name}
              className="flex flex-wrap justify-between gap-x-4 last:font-semibold"
            >
              <dt>{fieldLabel(field)}</dt>
              <dd className="tabular-nums">{amount === "" ? "—" : amount}</dd>
            </div>
          );
        })}
      </dl>
      {stale ? <p className="mt-2 text-muted-foreground">{t("ui.table.totals_stale")}</p> : null}
    </section>
  );
}
