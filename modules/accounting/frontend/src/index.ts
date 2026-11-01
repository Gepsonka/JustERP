import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { ChartOfAccountsPage } from "./ChartOfAccountsPage.js";
import { TrialBalancePage } from "./TrialBalancePage.js";
import { fetchBalance, fetchTrialBalance, listAccounts } from "./accountingApi.js";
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
export { TrialBalancePage } from "./TrialBalancePage.js";
export { fetchBalance, fetchTrialBalance, listAccounts } from "./accountingApi.js";
export type {
  AccountDocument,
  AccountListResponse,
  BalanceResponse,
  TrialBalanceResponse,
  TrialBalanceRow,
} from "./accountingApi.js";
export { accountKeys, buildAccountTree, useAccountBalance, useAccounts } from "./accounts.js";

export default defineFrontendModule({
  name: "accounting",
  widgets: {},
  slots: {},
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
