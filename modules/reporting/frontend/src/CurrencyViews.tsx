/**
 * How a report shows amounts in several currencies (issue #539): a chart in one
 * currency at a time, a number card with one figure per currency, and a note
 * where the currency is another one than the lines say, or not known.
 */
import { useI18n } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { useId, useState, type JSX } from "react";
import {
  currenciesOf,
  figuresOf,
  inCurrency,
  notedFields,
  showsAmounts,
  type CurrencyCode,
  type Figure,
} from "./currencies.js";
import { NumberCard, ReportChart, type ReportChartKind } from "./ReportChart.js";
import { toNumberFigure, type ReportPayload } from "./reportingApi.js";

/** The figures a card shows before somebody asks for the others. */
const SHOWN_FIGURES = 3;

/** What the numbers alone do not say about their currency. */
export function CurrencyNotes({ payload }: { payload: ReportPayload }): JSX.Element {
  const { t } = useI18n();
  return (
    <>
      {(["company", "unknown"] as const).map((kind) => {
        const fields = notedFields(payload, kind);
        return fields.length === 0 ? null : (
          <p key={kind} className="text-sm text-muted-foreground">
            {t(`reporting.currency.${kind}_note`, { fields: fields.join(", ") })}
          </p>
        );
      })}
    </>
  );
}

/** The chart of a report, in one currency at a time: two have no common axis. */
export function ReportCharts({
  payload,
  kind,
  title,
}: {
  payload: ReportPayload;
  kind: ReportChartKind;
  title: string;
}): JSX.Element {
  const { t } = useI18n();
  const id = useId();
  const [chosen, setChosen] = useState<CurrencyCode | undefined>(undefined);
  const currencies = currenciesOf(payload);
  const [mostUsed] = currencies;
  if (mostUsed === undefined) {
    return (
      <div className="space-y-2">
        <ReportChart payload={payload} kind={kind} title={title} />
        <CurrencyNotes payload={payload} />
      </div>
    );
  }
  // Another run of the report may not have the currency any more.
  const shown = chosen !== undefined && currencies.includes(chosen) ? chosen : mostUsed;
  const called = (code: CurrencyCode): string => code ?? t("reporting.currency.none");
  return (
    <div className="space-y-2">
      {currencies.length > 1 && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <label htmlFor={id}>{t("reporting.currency.label")}</label>
          <select
            id={id}
            value={currencies.indexOf(shown)}
            onChange={(event) => setChosen(currencies[Number(event.target.value)])}
            className="rounded border bg-background px-2 py-1"
          >
            {currencies.map((code, index) => (
              <option key={code ?? ""} value={index}>
                {called(code)}
              </option>
            ))}
          </select>
          <span className="text-muted-foreground">
            {t("reporting.currency.one_of", { count: currencies.length })}
          </span>
        </div>
      )}
      <ReportChart
        key={called(shown)}
        payload={inCurrency(payload, shown)}
        kind={kind}
        title={`${title} (${called(shown)})`}
      />
      <CurrencyNotes payload={payload} />
    </div>
  );
}

/** The number of a report: one per currency, the most used first. */
export function FiguresCard({
  title,
  payload,
}: {
  title: string;
  payload: ReportPayload;
}): JSX.Element {
  const { t } = useI18n();
  const [all, setAll] = useState(false);
  const figures = figuresOf(payload);
  if (figures[0]?.currency === undefined) {
    return (
      <div className="space-y-2">
        <NumberCard title={title} figure={toNumberFigure(payload)} />
        <CurrencyNotes payload={payload} />
      </div>
    );
  }
  const amounts = showsAmounts(payload);
  const text = ({ value, currency }: Figure): string => {
    const code = currency ?? t("reporting.currency.none");
    const number = value === null ? "—" : String(value);
    // "2 HUF" are two forints, but the measure counted two records in forints.
    return amounts ? `${number} ${code}` : `${code}: ${number}`;
  };
  const hidden = figures.length - SHOWN_FIGURES;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        <ul className="space-y-1" aria-live="polite">
          {(all ? figures : figures.slice(0, SHOWN_FIGURES)).map((figure) => (
            <li
              key={figure.currency ?? ""}
              className={`font-semibold wrap-anywhere ${figures.length === 1 ? "text-3xl" : "text-2xl"}`}
            >
              {text(figure)}
            </li>
          ))}
        </ul>
        {hidden > 0 && (
          <Button variant="ghost" size="sm" aria-expanded={all} onClick={() => setAll(!all)}>
            {all ? t("reporting.currency.fewer") : t("reporting.currency.more", { count: hidden })}
          </Button>
        )}
        <CurrencyNotes payload={payload} />
      </CardContent>
    </Card>
  );
}
