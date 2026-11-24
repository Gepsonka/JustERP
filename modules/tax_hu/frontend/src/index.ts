import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { TaxProviderWidget } from "./TaxProviderWidget.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`tax_hu.`), loaded only
 * when the pack is in the build.
 */
registerModuleCatalogs(
  "tax_hu",
  import.meta.glob("../../src/erp_tax_hu/i18n/*.json") as Record<string, CatalogLoader>,
);

export { TaxProviderWidget } from "./TaxProviderWidget.js";

export default defineFrontendModule({
  name: "tax_hu",
  widgets: {
    "core.TaxSettings.provider": TaxProviderWidget,
  },
  slots: {},
  routes: [],
  actions: [],
  navigation: [],
});
