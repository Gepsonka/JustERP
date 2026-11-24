import { useState, type JSX } from "react";
import { useI18n } from "@justerp/engine";
import { Badge, Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { Download, Landmark, Printer } from "lucide-react";
import {
  downloadStatementCsv,
  type BalanceSheetRow,
  type StatementQuery,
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
  isoToday,
  useBalanceSheetStatement,
} from "./statements.js";

function treeRows(rows: BalanceSheetRow[]): StatementTreeRow<BalanceSheetRow>[] {
  return rows.map((row) => ({
    key: row.synthetic ?? row.account ?? row.account_name,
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
 * Balance sheet (issue #62) as of one or more dates: assets, liabilities
 * and equity by the account tree, the computed current-year earnings line
 * and the accounting equation check.
 */
export function BalanceSheetPage(): JSX.Element {
  const { t, language } = useI18n();
  const [control, setControl] = useState<StatementControlValue>({
    from: "",
    to: "",
    asOf: isoToday(),
    compare: "",
  });
  const [drill, setDrill] = useState<DrillDownTarget | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const query: StatementQuery = { asOf: control.asOf, compare: control.compare };
  const statement = useBalanceSheetStatement(query);
  const title = t("accounting.statements.balance_sheet_title");
  const exportCsv = (): void => {
    setExportError(null);
    void downloadStatementCsv("balance_sheet", query).catch(() =>
      setExportError(t("accounting.statements.export_error")),
    );
  };
  const header = (
    <>
      <h1 className="mb-4 flex items-center gap-2 text-lg font-semibold">
        <Landmark aria-hidden className="size-5" />
        {title}
      </h1>
      <p className="mb-4 text-sm text-muted-foreground print:mb-2">
        {t("accounting.statements.base_currency_note")}
      </p>
      <StatementPeriodControls mode="as_of" value={control} onChange={setControl}>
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
  if (statement.isPending) {
    return (
      <section aria-label={title}>
        {header}
        <p role="status">{t("accounting.statements.loading")}</p>
      </section>
    );
  }
  if (statement.isError || statement.data === undefined) {
    return (
      <section aria-label={title}>
        {header}
        <p role="alert">{t("accounting.statements.load_error")}</p>
      </section>
    );
  }
  const data = statement.data;
  const lastColumn = data.columns.length - 1;
  const money = (value: string | undefined): string =>
    formatStatementMoney(value ?? "0", data.currency, language);
  const columns: StatementColumn<BalanceSheetRow>[] = data.columns.map((column, index) => ({
    key: `amount-${index}`,
    label: column.label,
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
        return change === null || change === undefined || change.percent === null
          ? "—"
          : formatStatementPercent(change.percent, language);
      },
    });
  }
  const assets = treeRows(data.rows.filter((row) => row.root_type === "Asset"));
  const liabilities = treeRows(data.rows.filter((row) => row.root_type === "Liability"));
  const equity = treeRows(data.rows.filter((row) => row.root_type === "Equity"));
  const footerFor = (total: string[], label: string): string[][] => [
    ["", label, ...total, ...(data.columns.length > 1 ? ["—", "—"] : [])],
  ];
  const drillFor = (row: BalanceSheetRow, accountName: string, accountId: string): void => {
    setDrill({
      accountId,
      accountName,
      from: null,
      to: data.columns[lastColumn]?.end_date ?? control.asOf,
      amount: row.amounts[lastColumn] ?? "0",
      kind: "balance_sheet",
    });
  };
  return (
    <section aria-label={title}>
      {header}
      <h2 className="mb-2 text-sm font-semibold">{t("accounting.statements.assets")}</h2>
      <StatementTreeGrid
        ariaLabel={t("accounting.statements.assets")}
        rows={assets}
        columns={columns}
        emptyLabel={t("accounting.statements.empty")}
        footerRows={footerFor(data.total_assets, t("accounting.statements.total_assets"))}
        onDrillDown={(row) => {
          if (row.accountId !== null) drillFor(row.data, row.label, row.accountId);
        }}
      />
      <h2 className="mb-2 mt-6 text-sm font-semibold">{t("accounting.statements.liabilities")}</h2>
      <StatementTreeGrid
        ariaLabel={t("accounting.statements.liabilities")}
        rows={liabilities}
        columns={columns}
        emptyLabel={t("accounting.statements.empty")}
        footerRows={footerFor(data.total_liabilities, t("accounting.statements.total_liabilities"))}
        onDrillDown={(row) => {
          if (row.accountId !== null) drillFor(row.data, row.label, row.accountId);
        }}
      />
      <h2 className="mb-2 mt-6 text-sm font-semibold">{t("accounting.statements.equity")}</h2>
      <StatementTreeGrid
        ariaLabel={t("accounting.statements.equity")}
        rows={equity}
        columns={columns}
        emptyLabel={t("accounting.statements.empty")}
        footerRows={footerFor(data.total_equity, t("accounting.statements.total_equity"))}
        onDrillDown={(row) => {
          if (row.accountId !== null) drillFor(row.data, row.label, row.accountId);
        }}
      />
      <Card className="mt-6">
        <CardHeader>
          <CardTitle>{t("accounting.statements.balance_check")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2">
          <Badge variant={data.balanced ? "secondary" : "destructive"}>
            {data.balanced
              ? t("accounting.statements.balanced")
              : t("accounting.statements.unbalanced")}
          </Badge>
          <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {data.columns.map((column, index) => (
              <div key={column.label} className="flex flex-col">
                <dt className="text-xs text-muted-foreground">{column.label}</dt>
                <dd className="tabular-nums">{money(data.difference[index])}</dd>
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
