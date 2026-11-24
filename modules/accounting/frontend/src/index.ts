import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { BalanceSheetPage } from "./BalanceSheetPage.js";
import { ChartOfAccountsPage } from "./ChartOfAccountsPage.js";
import { FiscalClosePanel } from "./FiscalClosePanel.js";
import { ProfitLossPage } from "./ProfitLossPage.js";
import { TrialBalancePage } from "./TrialBalancePage.js";
import {
  closePeriod,
  closeYear,
  downloadStatementCsv,
  fetchBalance,
  fetchBalanceSheetStatement,
  fetchDrillDown,
  fetchProfitLossStatement,
  fetchTrialBalance,
  fetchTrialBalanceStatement,
  fetchYearStatus,
  generatePeriods,
  listAccounts,
  reopenPeriod,
  reopenYear,
  statementSearch,
} from "./accountingApi.js";
import { accountKeys, buildAccountTree, useAccountBalance, useAccounts } from "./accounts.js";
import {
  formatStatementMoney,
  formatStatementPercent,
  isoStartOfYear,
  isoToday,
  statementKeys,
  useBalanceSheetStatement,
  useDrillDown,
  useProfitLossStatement,
  useTrialBalanceStatement,
} from "./statements.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`accounting.`), loaded
 * only when the module is in the build — nothing here touches kernel
 * strings.
 */
registerModuleCatalogs(
  "accounting",
  import.meta.glob("../../src/erp_accounting/i18n/*.json") as Record<string, CatalogLoader>,
);

export { BalanceSheetPage } from "./BalanceSheetPage.js";
export { ChartOfAccountsPage } from "./ChartOfAccountsPage.js";
export { DrillDownDialog } from "./DrillDownDialog.js";
export { FiscalClosePanel } from "./FiscalClosePanel.js";
export { ProfitLossPage } from "./ProfitLossPage.js";
export { StatementPeriodControls } from "./StatementPeriodControls.js";
export { StatementTreeGrid } from "./StatementTreeGrid.js";
export { TrialBalancePage } from "./TrialBalancePage.js";
export {
  closePeriod,
  closeYear,
  downloadStatementCsv,
  fetchBalance,
  fetchBalanceSheetStatement,
  fetchDrillDown,
  fetchProfitLossStatement,
  fetchTrialBalance,
  fetchTrialBalanceStatement,
  fetchYearStatus,
  generatePeriods,
  listAccounts,
  reopenPeriod,
  reopenYear,
  statementSearch,
} from "./accountingApi.js";
export type {
  AccountDocument,
  AccountListResponse,
  BalanceResponse,
  BalanceSheetRow,
  BalanceSheetStatementResponse,
  DrillDownEntry,
  DrillDownResponse,
  DrillDownVoucher,
  FiscalPeriodStatus,
  FiscalYearStatus,
  ProfitAndLossRow,
  ProfitAndLossStatementResponse,
  StatementChange,
  StatementPeriod,
  StatementQuery,
  TrialBalanceResponse,
  TrialBalanceRow,
  TrialBalanceStatementResponse,
  TrialBalanceStatementRow,
} from "./accountingApi.js";
export {
  formatStatementMoney,
  formatStatementPercent,
  isoStartOfYear,
  isoToday,
  statementKeys,
  useBalanceSheetStatement,
  useDrillDown,
  useProfitLossStatement,
  useTrialBalanceStatement,
} from "./statements.js";
export { accountKeys, buildAccountTree, useAccountBalance, useAccounts } from "./accounts.js";

export default defineFrontendModule({
  name: "accounting",
  widgets: {},
  slots: {
    "accounting.FiscalYear.form.footer": FiscalClosePanel,
  },
  routes: [
    {
      path: "/app/accounting/chart",
      component: ChartOfAccountsPage,
      permission: "accounting.Account:read",
    },
    {
      path: "/app/accounting/trial-balance",
      component: TrialBalancePage,
      permission: "accounting.GLEntry:read",
    },
    {
      path: "/app/accounting/profit-loss",
      component: ProfitLossPage,
      permission: "accounting.GLEntry:read",
    },
    {
      path: "/app/accounting/balance-sheet",
      component: BalanceSheetPage,
      permission: "accounting.GLEntry:read",
    },
  ],
  actions: [],
  navigation: [],
});
