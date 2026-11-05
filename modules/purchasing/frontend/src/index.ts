import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { makeReceipt, listWarehouses } from "./purchasingApi.js";
import { MakeReceiptButton } from "./MakeReceiptButton.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`purchasing.`), loaded
 * only when the module is in the build — nothing here touches kernel
 * strings.
 */
registerModuleCatalogs(
  "purchasing",
  import.meta.glob("../../src/erp_purchasing/i18n/*.json") as Record<string, CatalogLoader>,
);

export { MakeReceiptButton } from "./MakeReceiptButton.js";
export { listWarehouses, makeReceipt } from "./purchasingApi.js";
export type { MadeRef, ReceiptLineRequest, WarehouseOption } from "./purchasingApi.js";

export default defineFrontendModule({
  name: "purchasing",
  widgets: {},
  slots: {
    "purchasing.PurchaseOrder.form.actions": MakeReceiptButton,
  },
  routes: [],
  actions: [],
  navigation: [],
});
