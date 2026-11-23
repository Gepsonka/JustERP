import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { INVOICE_ENTITY, makeInvoice } from "./invoicingApi.js";
import { MakeInvoiceButton } from "./MakeInvoiceButton.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`invoicing.`), loaded
 * only when the module is in the build — nothing here touches kernel
 * strings.
 */
registerModuleCatalogs(
  "invoicing",
  import.meta.glob("../../src/erp_invoicing/i18n/*.json") as Record<string, CatalogLoader>,
);

export { INVOICE_ENTITY, makeInvoice } from "./invoicingApi.js";
export type {
  InvoiceLineSelection,
  InvoiceSource,
  MadeDocument,
  MadeInvoice,
  MakeInvoiceInput,
} from "./invoicingApi.js";
export { MakeInvoiceButton } from "./MakeInvoiceButton.js";

export default defineFrontendModule({
  name: "invoicing",
  widgets: {},
  slots: {
    "sales.SalesOrder.form.actions": MakeInvoiceButton,
    "sales.DeliveryNote.form.actions": MakeInvoiceButton,
    "purchasing.PurchaseOrder.form.actions": MakeInvoiceButton,
    "purchasing.PurchaseReceipt.form.actions": MakeInvoiceButton,
  },
  routes: [],
  actions: [],
  navigation: [],
});
