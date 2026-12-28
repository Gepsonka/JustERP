import { type FieldDef, fieldLabel } from "@justerp/engine";
import { Fragment, type JSX } from "react";
import { useUiText } from "../text.js";
import { formatFieldValue } from "./field-display.js";
import { amountCurrency, inCurrency } from "./NumberWidget.js";

export interface TableTotalsProps {
  /** Amount fields of the parent document, in form order. */
  totals: FieldDef[];
  /** Name of the one that counts: it stands out. */
  headline?: string;
  values: Record<string, unknown>;
  currency?: string;
  locale?: string;
  /** The rows changed since the server computed these amounts. */
  stale: boolean;
}

/**
 * Where it is too narrow, `1 026,90 USD` may put its currency in the next line,
 * and then the digits between two groups: they must not leave the card.
 */
function breakable(amount: string): JSX.Element[] {
  const groups = amount.replace(/\u00a0(?=\D+$)/, " ").split(/(?<=\d\D)(?=\d{3}(?!\d))/);
  return groups.map((group, index) => (
    // eslint-disable-next-line react/no-array-index-key -- parts of one text, which has no other order
    <Fragment key={index}>
      {index > 0 ? <wbr /> : null}
      {group}
    </Fragment>
  ));
}

/**
 * The document's amounts next to its rows, so nobody has to scroll to a
 * later section. The server computes them, so edited rows say that the
 * figures follow on save instead of showing a guess.
 */
export function TableTotals({
  totals,
  headline,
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
      className="rounded-md bg-muted p-3 text-sm md:max-w-full md:min-w-[min(18rem,100%)] md:self-end"
    >
      <dl className="flex flex-col gap-1 [&_strong]:font-semibold">
        {totals.map((field) => {
          const amount = formatFieldValue(
            inCurrency(field, amountCurrency(field, values)),
            values[field.name],
            options,
          );
          const Text = field.name === headline ? "strong" : "span";
          return (
            <div key={field.name} className="flex flex-wrap justify-between gap-x-4">
              <dt className="[overflow-wrap:anywhere]">
                <Text>{fieldLabel(field)}</Text>
              </dt>
              <dd className="tabular-nums">
                <Text>{amount === "" ? "—" : breakable(amount)}</Text>
              </dd>
            </div>
          );
        })}
      </dl>
      {stale ? <p className="mt-2 text-muted-foreground">{t("ui.table.totals_stale")}</p> : null}
    </section>
  );
}
