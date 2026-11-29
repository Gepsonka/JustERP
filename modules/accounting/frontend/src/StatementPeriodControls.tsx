import { useI18n } from "@justerp/engine";
import {
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@justerp/ui";
import type { JSX, ReactNode } from "react";
import type { FiscalPeriodOption, FiscalYearOption } from "./accountingApi.js";
import type { StatementControlValue, StatementSelectionMode } from "./statements.js";

export interface StatementPeriodControlsProps {
  /** Range mode (trial balance, P&L) or a single balance-sheet as-of date. */
  mode: "range" | "as_of";
  value: StatementControlValue;
  onChange: (next: StatementControlValue) => void;
  fiscalYears: FiscalYearOption[];
  fiscalPeriods: FiscalPeriodOption[];
  /** Page actions (print, CSV) rendered beside the selectors. */
  children?: ReactNode;
}

const SELECTIONS: { value: StatementSelectionMode; key: string }[] = [
  { value: "dates", key: "accounting.statements.selection_dates" },
  { value: "fiscal_year", key: "accounting.statements.selection_fiscal_year" },
  { value: "fiscal_period", key: "accounting.statements.selection_fiscal_period" },
  { value: "custom", key: "accounting.statements.selection_custom" },
];

/**
 * Period/as-of selector for every statement page: explicit dates, a
 * fiscal year, a fiscal period, or a custom list of columns. Blank
 * inputs are omitted from the request, so a partially typed date never
 * 400s; comparison presets are hidden for custom column lists.
 */
export function StatementPeriodControls({
  mode,
  value,
  onChange,
  fiscalYears,
  fiscalPeriods,
  children,
}: StatementPeriodControlsProps): JSX.Element {
  const { t } = useI18n();
  const select = (selection: StatementSelectionMode): void => {
    onChange({
      ...value,
      selection,
      fiscalYear:
        selection !== "dates" && selection !== "custom" && value.fiscalYear === ""
          ? (fiscalYears[0]?.id ?? "")
          : value.fiscalYear,
    });
  };
  return (
    <div className="mb-4 flex flex-wrap items-end gap-3 print:hidden">
      <div className="grid gap-1">
        <Label htmlFor="statement-selection">{t("accounting.statements.selection")}</Label>
        <Select
          value={value.selection}
          onValueChange={(next) => select(next as StatementSelectionMode)}
        >
          <SelectTrigger id="statement-selection" aria-label={t("accounting.statements.selection")}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {SELECTIONS.map((selection) => (
              <SelectItem key={selection.value} value={selection.value}>
                {t(selection.key)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {value.selection === "dates" ? (
        mode === "range" ? (
          <>
            <div className="grid gap-1">
              <Label htmlFor="statement-from">{t("accounting.statements.from")}</Label>
              <Input
                id="statement-from"
                type="date"
                value={value.from}
                onChange={(event) => onChange({ ...value, from: event.target.value })}
              />
            </div>
            <div className="grid gap-1">
              <Label htmlFor="statement-to">{t("accounting.statements.to")}</Label>
              <Input
                id="statement-to"
                type="date"
                value={value.to}
                onChange={(event) => onChange({ ...value, to: event.target.value })}
              />
            </div>
          </>
        ) : (
          <div className="grid gap-1">
            <Label htmlFor="statement-as-of">{t("accounting.statements.as_of")}</Label>
            <Input
              id="statement-as-of"
              type="date"
              value={value.asOf}
              onChange={(event) => onChange({ ...value, asOf: event.target.value })}
            />
          </div>
        )
      ) : null}
      {value.selection === "fiscal_year" ? (
        <div className="grid gap-1">
          <Label htmlFor="statement-fiscal-year">{t("accounting.statements.fiscal_year")}</Label>
          <Select
            value={value.fiscalYear}
            onValueChange={(next) => onChange({ ...value, fiscalYear: next })}
          >
            <SelectTrigger
              id="statement-fiscal-year"
              aria-label={t("accounting.statements.fiscal_year")}
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {fiscalYears.map((year) => (
                <SelectItem key={year.id} value={year.id}>
                  {year.year_name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      ) : null}
      {value.selection === "fiscal_period" ? (
        <>
          <div className="grid gap-1">
            <Label htmlFor="statement-fiscal-year">{t("accounting.statements.fiscal_year")}</Label>
            <Select
              value={value.fiscalYear}
              onValueChange={(next) => onChange({ ...value, fiscalYear: next, fiscalPeriod: "" })}
            >
              <SelectTrigger
                id="statement-fiscal-year"
                aria-label={t("accounting.statements.fiscal_year")}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {fiscalYears.map((year) => (
                  <SelectItem key={year.id} value={year.id}>
                    {year.year_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-1">
            <Label htmlFor="statement-fiscal-period">
              {t("accounting.statements.fiscal_period")}
            </Label>
            <Select
              value={value.fiscalPeriod}
              onValueChange={(next) => onChange({ ...value, fiscalPeriod: next })}
            >
              <SelectTrigger
                id="statement-fiscal-period"
                aria-label={t("accounting.statements.fiscal_period")}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {fiscalPeriods.map((period) => (
                  <SelectItem key={period.id} value={period.id}>
                    {period.period_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </>
      ) : null}
      {value.selection === "custom" ? (
        <div className="grid min-w-80 gap-1">
          <Label htmlFor="statement-custom-periods">
            {t("accounting.statements.custom_periods")}
          </Label>
          <Input
            id="statement-custom-periods"
            value={value.customPeriods}
            placeholder={t("accounting.statements.custom_periods_placeholder")}
            onChange={(event) => onChange({ ...value, customPeriods: event.target.value })}
          />
        </div>
      ) : null}
      {value.selection !== "custom" ? (
        <div className="grid gap-1">
          <Label htmlFor="statement-compare">{t("accounting.statements.compare")}</Label>
          <Select
            value={value.compare === "" ? "none" : value.compare}
            onValueChange={(next) =>
              onChange({
                ...value,
                compare: next === "none" ? "" : (next as StatementControlValue["compare"]),
              })
            }
          >
            <SelectTrigger id="statement-compare" aria-label={t("accounting.statements.compare")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">{t("accounting.statements.compare_none")}</SelectItem>
              <SelectItem value="previous_period">
                {t("accounting.statements.compare_previous_period")}
              </SelectItem>
              <SelectItem value="previous_year">
                {t("accounting.statements.compare_previous_year")}
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
      ) : null}
      {children !== undefined ? <div className="flex items-center gap-2">{children}</div> : null}
    </div>
  );
}
