import { ApiError, useI18n } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { Download, Printer, TrendingUp } from "lucide-react";
import { useState, type JSX } from "react";
import { downloadStatementCsv, type ProfitAndLossRow } from "./accountingApi.js";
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
  useProfitLossStatement,
  useStatementDefaults,
  type StatementControlValue,
} from "./statements.js";
import {
  StatementTreeGrid,
  type StatementColumn,
  type StatementTreeRow,
} from "./StatementTreeGrid.js";

function treeRows(rows: ProfitAndLossRow[]): StatementTreeRow<ProfitAndLossRow>[] {
  return rows.map((row) => ({
    key: row.account,
    parent: row.parent_account,
    depth: row.depth,
    isGroup: row.is_group,
    code: row.account_code,
    label: row.account_name,
    accountId: row.account,
    data: row,
  }));
}

/**
 * Profit and loss (issue #62): income and expense over one or more
 * periods, grouped by the account tree, with the net result. Year-end
 * closing journals are excluded, so a closed year reads like an open one.
 */
export function ProfitLossPage(): JSX.Element {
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
  const statement = useProfitLossStatement(query);
  const title = t("accounting.statements.profit_loss_title");
  const exportCsv = (): void => {
    setExportError(null);
    void downloadStatementCsv("profit_loss", query).catch(() =>
      setExportError(t("accounting.statements.export_error")),
    );
  };
  const header = (
    <>
      <h1 className="mb-4 flex items-center gap-2 text-lg font-semibold">
        <TrendingUp aria-hidden className="size-5" />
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
        {statement.data?.can_export === true ? (
          <Button type="button" variant="outline" size="sm" onClick={exportCsv}>
            <Download aria-hidden className="size-4" />
            {t("accounting.statements.export_csv")}
          </Button>
        ) : null}
      </StatementPeriodControls>
      {exportError !== null ? <p role="alert">{exportError}</p> : null}
    </>
  );
  if (statement.isPending) {
    return (
      <section aria-label={title}>
        {header}
        <p role="status">{t("accounting.statements.loading")}</p>
      </section>
    );
  }
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  if (statement.isError || statement.data === undefined) {
    const forbidden = statement.error instanceof ApiError && statement.error.status === 403;
    return (
      <section aria-label={title}>
        {header}
        <p role="alert">
          {forbidden ? t("accounting.statements.forbidden") : t("accounting.statements.load_error")}
        </p>
      </section>
    );
  }
  const data = statement.data;
  const lastColumn = data.columns.length - 1;
  const money = (value: string | undefined): string =>
    formatStatementMoney(value ?? "0", data.currency, language);
  const columns: StatementColumn<ProfitAndLossRow>[] = data.columns.map((column, index) => ({
    key: `amount-${index}`,
    label: statementColumnLabel(column, language, t),
    render: (row) => money(row.data.amounts[index]),
  }));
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
  const incomeRows = treeRows(data.rows.filter((row) => row.root_type === "Income"));
  const expenseRows = treeRows(data.rows.filter((row) => row.root_type === "Expense"));
  const footerFor = (total: string[], label: string): string[][] => [
    ["", label, ...total, ...(data.columns.length > 1 ? ["—", "—"] : [])],
  ];
  const drillFor = (row: ProfitAndLossRow, accountName: string): void => {
    const column = data.columns[lastColumn];
    setDrill({
      accountId: row.account,
      accountName,
      from: column?.start_date ?? null,
      to: column?.end_date ?? null,
      amount: row.amounts[lastColumn] ?? "0",
      excludeClosing: true,
    });
  };
  return (
    <section aria-label={title}>
      {header}
      <h2 className="mb-2 text-sm font-semibold">{t("accounting.statements.income")}</h2>
      <StatementTreeGrid
        ariaLabel={t("accounting.statements.income")}
        rows={incomeRows}
        columns={columns}
        emptyLabel={t("accounting.statements.empty")}
        footerRows={footerFor(data.income_total, t("accounting.statements.income_total"))}
        onDrillDown={(row) => {
          if (row.accountId !== null) drillFor(row.data, row.label);
        }}
      />
      <h2 className="mb-2 mt-6 text-sm font-semibold">{t("accounting.statements.expense")}</h2>
      <StatementTreeGrid
        ariaLabel={t("accounting.statements.expense")}
        rows={expenseRows}
        columns={columns}
        emptyLabel={t("accounting.statements.empty")}
        footerRows={footerFor(data.expense_total, t("accounting.statements.expense_total"))}
        onDrillDown={(row) => {
          if (row.accountId !== null) drillFor(row.data, row.label);
        }}
      />
      <Card className="mt-6">
        <CardHeader>
          <CardTitle>{t("accounting.statements.net_profit")}</CardTitle>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {data.columns.map((column, index) => (
              // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
              <div key={`${column.label}-${index}`} className="flex flex-col">
                <dt className="text-xs text-muted-foreground">{column.label}</dt>
                <dd className="text-lg font-semibold tabular-nums">
                  {money(data.net_profit[index])}
                </dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>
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
