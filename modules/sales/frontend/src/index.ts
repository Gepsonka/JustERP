import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { makeDelivery, makeOrder, listWarehouses } from "./salesApi.js";
import { MakeDeliveryButton } from "./MakeDeliveryButton.js";
import { MakeOrderButton } from "./MakeOrderButton.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`sales.`), loaded only
 * when the module is in the build — nothing here touches kernel strings.
 */
registerModuleCatalogs(
  "sales",
  import.meta.glob("../../src/erp_sales/i18n/*.json") as Record<string, CatalogLoader>,
);

export { MakeDeliveryButton } from "./MakeDeliveryButton.js";
export { MakeOrderButton } from "./MakeOrderButton.js";
export { listWarehouses, makeDelivery, makeOrder } from "./salesApi.js";
export type {
  DeliveryLineRequest,
  MadeDocument,
  WarehouseOption,
} from "./salesApi.js";

export default defineFrontendModule({
  name: "sales",
  widgets: {},
  slots: {
    "sales.Quotation.form.actions": MakeOrderButton,
    "sales.SalesOrder.form.actions": MakeDeliveryButton,
  },
  routes: [],
  actions: [],
  navigation: [],
});
