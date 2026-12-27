import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { BaseCurrencyField } from "./BaseCurrencyField.js";
import { CustomerField } from "./CustomerField.js";
import { InvoiceHints } from "./InvoiceHints.js";
import { MakeInvoiceButton } from "./MakeInvoiceButton.js";
import { TaxNumberField } from "./TaxNumberField.js";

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
  widgets: {
    "invoicing.InvoiceSettings.base_currency": BaseCurrencyField,
    "invoicing.SalesInvoice.customer_id": CustomerField,
    "invoicing.SalesInvoice.tax_number": TaxNumberField,
    "invoicing.PurchaseInvoice.tax_number": TaxNumberField,
  },
  slots: {
    "invoicing.SalesInvoice.form.notices": InvoiceHints,
    "sales.SalesOrder.form.actions": MakeInvoiceButton,
    "sales.DeliveryNote.form.actions": MakeInvoiceButton,
    "purchasing.PurchaseOrder.form.actions": MakeInvoiceButton,
    "purchasing.PurchaseReceipt.form.actions": MakeInvoiceButton,
  },
  routes: [],
  navigation: [],
});
