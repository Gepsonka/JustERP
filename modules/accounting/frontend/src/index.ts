import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { ChartOfAccountsPage } from "./ChartOfAccountsPage.js";
import { FiscalClosePanel } from "./FiscalClosePanel.js";
import { TrialBalancePage } from "./TrialBalancePage.js";
import {
  closePeriod,
  closeYear,
  fetchBalance,
  fetchTrialBalance,
  fetchYearStatus,
  generatePeriods,
  listAccounts,
  reopenPeriod,
  reopenYear,
} from "./accountingApi.js";
import { accountKeys, buildAccountTree, useAccountBalance, useAccounts } from "./accounts.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`accounting.`), loaded
 * only when the module is in the build — nothing here touches kernel
 * strings.
 */
registerModuleCatalogs(
  "accounting",
  import.meta.glob("../../src/erp_accounting/i18n/*.json") as Record<string, CatalogLoader>,
);

export { ChartOfAccountsPage } from "./ChartOfAccountsPage.js";
export { FiscalClosePanel } from "./FiscalClosePanel.js";
export { TrialBalancePage } from "./TrialBalancePage.js";
export {
  closePeriod,
  closeYear,
  fetchBalance,
  fetchTrialBalance,
  fetchYearStatus,
  generatePeriods,
  listAccounts,
  reopenPeriod,
  reopenYear,
} from "./accountingApi.js";
export type {
  AccountDocument,
  AccountListResponse,
  BalanceResponse,
  FiscalPeriodStatus,
  FiscalYearStatus,
  TrialBalanceResponse,
  TrialBalanceRow,
} from "./accountingApi.js";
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
      permission: "accounting.AccountBalance:read",
    },
  ],
  actions: [],
  navigation: [],
});
