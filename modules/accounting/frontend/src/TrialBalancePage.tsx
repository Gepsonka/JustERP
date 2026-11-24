import { useState, type JSX } from "react";
import { useI18n } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { Download, Printer, Scale } from "lucide-react";
import {
  downloadStatementCsv,
  type StatementQuery,
  type TrialBalanceStatementRow,
} from "./accountingApi.js";
import { DrillDownDialog, type DrillDownTarget } from "./DrillDownDialog.js";
import { StatementPeriodControls, type StatementControlValue } from "./StatementPeriodControls.js";
import {
  StatementTreeGrid,
  type StatementColumn,
  type StatementTreeRow,
} from "./StatementTreeGrid.js";
import {
  formatStatementMoney,
  formatStatementPercent,
  isoStartOfYear,
  isoToday,
  useTrialBalanceStatement,
} from "./statements.js";

/**
 * Trial balance (issue #62): opening, period movement and closing balances
 * per account, one column group per period, with comparison and drill-down.
 */
export function TrialBalancePage(): JSX.Element {
  const { t, language } = useI18n();
  const [control, setControl] = useState<StatementControlValue>({
    from: isoStartOfYear(),
    to: isoToday(),
    asOf: "",
    compare: "",
  });
  const [drill, setDrill] = useState<DrillDownTarget | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const query: StatementQuery = {
    fromDate: control.from,
    toDate: control.to,
    compare: control.compare,
  };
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
      <StatementPeriodControls mode="range" value={control} onChange={setControl}>
        <Button type="button" variant="outline" size="sm" onClick={() => window.print()}>
          <Printer aria-hidden className="size-4" />
          {t("accounting.statements.print")}
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={exportCsv}>
          <Download aria-hidden className="size-4" />
          {t("accounting.statements.export_csv")}
        </Button>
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
  if (trial.isError || trial.data === undefined) {
    return (
      <section aria-label={title}>
        {header}
        <p role="alert">{t("accounting.statements.load_error")}</p>
      </section>
    );
  }
  const data = trial.data;
  const lastColumn = data.columns.length - 1;
  const money = (value: string | undefined): string =>
    formatStatementMoney(value ?? "0", data.currency, language);
  const drillFor = (
    row: TrialBalanceStatementRow,
    accountName: string,
    accountId: string,
  ): void => {
    setDrill({
      accountId,
      accountName,
      from: control.from,
      to: control.to,
      amount: row.closing_net[lastColumn] ?? "0",
      kind: "trial_balance",
    });
  };
  const columns: StatementColumn<TrialBalanceStatementRow>[] = [];
  data.columns.forEach((column, index) => {
    const group = column.label;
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
        return change === null || change === undefined || change.percent === null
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
      <StatementTreeGrid
        ariaLabel={title}
        rows={rows}
        columns={columns}
        emptyLabel={t("accounting.statements.empty")}
        footerRows={footerRows}
        onDrillDown={(row) => {
          if (row.accountId !== null) {
            drillFor(row.data, row.label, row.accountId);
          }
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
