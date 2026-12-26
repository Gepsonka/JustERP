import { ApiError, useI18n } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { Download, Printer, Scale } from "lucide-react";
import { useState, type JSX } from "react";
import { downloadStatementCsv, type TrialBalanceStatementRow } from "./accountingApi.js";
import { DrillDownDialog, type DrillDownTarget } from "./DrillDownDialog.js";
import { StatementPeriodControls } from "./StatementPeriodControls.js";
import {
  formatStatementMoney,
  formatStatementPercent,
  statementColumnLabel,
  isoStartOfYear,
  isoToday,
  queryFromControl,
  useFiscalPeriods,
  useFiscalYears,
  useStatementDefaults,
  useTrialBalanceStatement,
  type StatementControlValue,
} from "./statements.js";
import {
  StatementTreeGrid,
  type StatementColumn,
  type StatementTreeRow,
} from "./StatementTreeGrid.js";

/**
 * Trial balance (issue #62): opening, period movement and closing balances
 * per account, one column group per period, with comparison and drill-down.
 * Movement excludes year-end closing journals; opening and closing balances
 * include them.
 */
export function TrialBalancePage(): JSX.Element {
  const { t, language } = useI18n();
  const [control, setControl] = useState<StatementControlValue>({
    from: isoStartOfYear(),
    to: isoToday(),
    asOf: "",
    compare: "",
    selection: "dates",
    fiscalYear: "",
    fiscalPeriod: "",
    customPeriods: "",
  });
  const [drill, setDrill] = useState<DrillDownTarget | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const picker = control.selection === "fiscal_year" || control.selection === "fiscal_period";
  const years = useFiscalYears(picker);
  const periods = useFiscalPeriods(control.fiscalYear, control.selection === "fiscal_period");
  useStatementDefaults(control, setControl, years.data ?? [], periods.data ?? []);
  const query = queryFromControl(control, "range");
  const trial = useTrialBalanceStatement(query);
  const title = t("accounting.statements.trial_balance_title");
  const exportCsv = (): void => {
    setExportError(null);
    void downloadStatementCsv("trial_balance", query).catch(() =>
      setExportError(t("accounting.statements.export_error")),
    );
  };
  const header = (
    <>
      <h1 className="mb-4 flex items-center gap-2 text-lg font-semibold">
        <Scale aria-hidden className="size-5" />
        {title}
      </h1>
      <p className="mb-4 text-sm text-muted-foreground print:mb-2">
        {t("accounting.statements.base_currency_note")}
      </p>
      <StatementPeriodControls
        mode="range"
        value={control}
        onChange={setControl}
        fiscalYears={years.data ?? []}
        fiscalPeriods={periods.data ?? []}
      >
        <Button type="button" variant="outline" size="sm" onClick={() => window.print()}>
          <Printer aria-hidden className="size-4" />
          {t("accounting.statements.print")}
        </Button>
        {trial.data?.can_export === true ? (
          <Button type="button" variant="outline" size="sm" onClick={exportCsv}>
            <Download aria-hidden className="size-4" />
            {t("accounting.statements.export_csv")}
          </Button>
        ) : null}
      </StatementPeriodControls>
      {exportError !== null ? <p role="alert">{exportError}</p> : null}
    </>
  );
  if (trial.isPending) {
    return (
      <section aria-label={title}>
        {header}
        <p role="status">{t("accounting.statements.loading")}</p>
      </section>
    );
  }
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  if (trial.isError || trial.data === undefined) {
    const forbidden = trial.error instanceof ApiError && trial.error.status === 403;
    return (
      <section aria-label={title}>
        {header}
        <p role="alert">
          {forbidden ? t("accounting.statements.forbidden") : t("accounting.statements.load_error")}
        </p>
      </section>
    );
  }
  const data = trial.data;
  const lastColumn = data.columns.length - 1;
  const money = (value: string | undefined): string =>
    formatStatementMoney(value ?? "0", data.currency, language);
  const drillFor = (row: TrialBalanceStatementRow, accountName: string): void => {
    const column = data.columns[lastColumn];
    setDrill({
      accountId: row.account,
      accountName,
      from: column?.start_date ?? null,
      to: column?.end_date ?? null,
      amount: row.period_net[lastColumn] ?? "0",
      excludeClosing: true,
    });
  };
  const columns: StatementColumn<TrialBalanceStatementRow>[] = [];
  data.columns.forEach((column, index) => {
    const group = statementColumnLabel(column, language, t);
    for (const [suffix, label, pick] of [
      ["opening_debit", t("accounting.statements.opening_debit"), "opening_debit"],
      ["opening_credit", t("accounting.statements.opening_credit"), "opening_credit"],
      ["period_debit", t("accounting.statements.period_debit"), "period_debit"],
      ["period_credit", t("accounting.statements.period_credit"), "period_credit"],
      ["closing_debit", t("accounting.statements.closing_debit"), "closing_debit"],
      ["closing_credit", t("accounting.statements.closing_credit"), "closing_credit"],
    ] as const) {
      columns.push({
        key: `${index}-${suffix}`,
        label,
        group,
        render: (row) => money(row.data[pick][index]),
      });
    }
  });
  if (data.columns.length > 1) {
    columns.push({
      key: "change",
      label: t("accounting.statements.change"),
      render: (row) => {
        const change = row.data.changes[lastColumn];
        return change === null || change === undefined ? "—" : money(change.absolute);
      },
    });
    columns.push({
      key: "change_percent",
      label: t("accounting.statements.change_percent"),
      render: (row) => {
        const change = row.data.changes[lastColumn];
        return change?.percent === null || change?.percent === undefined
          ? "—"
          : formatStatementPercent(change.percent, language);
      },
    });
  }
  const rows: StatementTreeRow<TrialBalanceStatementRow>[] = data.rows.map((row) => ({
    key: row.account,
    parent: row.parent_account,
    depth: row.depth,
    isGroup: row.is_group,
    code: row.account_code,
    label: row.account_name,
    accountId: row.account,
    data: row,
  }));
  const footerRows: string[][] = [];
  const totals = ["", t("accounting.statements.total")];
  for (let index = 0; index < data.columns.length; index += 1) {
    totals.push(
      money(data.total_opening_debit[index]),
      money(data.total_opening_credit[index]),
      money(data.total_period_debit[index]),
      money(data.total_period_credit[index]),
      money(data.total_closing_debit[index]),
      money(data.total_closing_credit[index]),
    );
  }
  if (data.columns.length > 1) totals.push("—", "—");
  footerRows.push(totals);
  const balanced =
    data.total_opening_debit.every((value, index) => value === data.total_opening_credit[index]) &&
    data.total_period_debit.every((value, index) => value === data.total_period_credit[index]) &&
    data.total_closing_debit.every((value, index) => value === data.total_closing_credit[index]);
  return (
    <section aria-label={title}>
      {header}
      <p role={balanced ? "status" : "alert"} className="mb-2 text-sm">
        {balanced
          ? t("accounting.statements.trial_balance_balanced")
          : t("accounting.statements.trial_balance_unbalanced")}
      </p>
      <p className="mb-2 text-xs text-muted-foreground print:mb-1">
        {t("accounting.statements.trial_balance_closing_note")}
      </p>
      <StatementTreeGrid
        ariaLabel={title}
        rows={rows}
        columns={columns}
        emptyLabel={t("accounting.statements.empty")}
        footerRows={footerRows}
        onDrillDown={(row) => {
          if (row.accountId !== null) drillFor(row.data, row.label);
        }}
      />
      <DrillDownDialog
        target={drill}
        currency={data.currency}
        onOpenChange={(open) => {
          if (!open) setDrill(null);
        }}
      />
    </section>
  );
}
