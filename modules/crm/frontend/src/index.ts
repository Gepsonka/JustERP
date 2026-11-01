import {
  defineFrontendModule,
  registerModuleCatalogs,
  type CatalogLoader,
} from "@justerp/engine";
import { convertLead } from "./convertApi.js";
import { ConvertLeadPanel } from "./ConvertLeadPanel.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`crm.`), loaded only
 * when the module is in the build — nothing here touches kernel strings.
 */
registerModuleCatalogs(
  "crm",
  import.meta.glob("../../src/erp_crm/i18n/*.json") as Record<string, CatalogLoader>,
);

export { ConvertLeadPanel } from "./ConvertLeadPanel.js";
export { convertLead, fetchLead } from "./convertApi.js";
export type { ConvertLeadResult, ConvertedRef, LeadDocument } from "./convertApi.js";

export default defineFrontendModule({
  name: "crm",
  widgets: {},
  slots: {
    "crm.Lead.form.footer": ConvertLeadPanel,
  },
  routes: [],
  actions: [
    {
      entity: "crm.Lead",
      label: "Convert to opportunity",
      placement: "form.menu",
      feature: "crm.lead_conversion",
      run: (doc) => {
        if (typeof doc !== "object" || doc === null) return;
        const id = (doc as { id?: unknown }).id;
        if (typeof id !== "string" || id.length === 0) return;
        return convertLead(id).then(() => undefined);
      },
    },
  ],
  navigation: [],
});
