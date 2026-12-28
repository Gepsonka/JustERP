import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { DeleteStatementAction } from "./DeleteStatementButton.js";
import { ReconciliationPage } from "./ReconciliationPage.js";
import { RegisterPaymentButton } from "./RegisterPaymentButton.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`payments.`), loaded
 * only when the module is in the build — nothing here touches kernel
 * strings.
 */
registerModuleCatalogs(
  "payments",
  import.meta.glob("../../src/erp_payments/i18n/*.json") as Record<string, CatalogLoader>,
);

export * from "./paymentsApi.js";
export { ReconciliationPage } from "./ReconciliationPage.js";
export { RegisterPaymentButton } from "./RegisterPaymentButton.js";

export default defineFrontendModule({
  name: "payments",
  widgets: {},
  slots: {
    "invoicing.SalesInvoice.form.actions": RegisterPaymentButton,
    "invoicing.PurchaseInvoice.form.actions": RegisterPaymentButton,
    "payments.BankStatement.form.actions": DeleteStatementAction,
  },
  routes: [
    {
      path: "/app/payments/reconciliation",
      component: ReconciliationPage,
      permission: "payments.BankStatementLine:read",
    },
  ],
  navigation: [],
});
