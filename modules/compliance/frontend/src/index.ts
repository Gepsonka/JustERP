import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { AnonymizationWizard } from "./AnonymizationWizard.js";
import { ExportList } from "./ExportList.js";
import { SubjectRequest } from "./SubjectRequest.js";

/**
 * Module catalogs (issue 254 §5): own namespace (`compliance.`), loaded
 * only when the module is in the build — nothing here touches kernel strings.
 */
registerModuleCatalogs(
  "compliance",
  import.meta.glob("../../src/erp_compliance/i18n/*.json") as Record<string, CatalogLoader>,
);

export { AnonymizationWizard } from "./AnonymizationWizard.js";
export { ExportList } from "./ExportList.js";
export { SubjectRequest } from "./SubjectRequest.js";
export { createComplianceClient, ComplianceApiError } from "./complianceApi.js";
export type {
  AnonymizationLogEntry,
  AnonymizationRun,
  AnonymizationScope,
  ComplianceClient,
  ExportDownload,
  ExportJob,
} from "./complianceApi.js";

export default defineFrontendModule({
  name: "compliance",

  // No route `permission`: these pages are Tenant Admin only by server-side
  // enforcement (the API returns 403 otherwise). The shell has no
  // tenant-admin route predicate; inventing one would be misleading.
  routes: [
    {
      path: "/compliance/exports",
      component: ExportList as unknown as import("react").ComponentType<Record<string, unknown>>,
    },
    {
      path: "/compliance/anonymization",
      component: AnonymizationWizard as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
    },
    {
      path: "/compliance/subject",
      component: SubjectRequest as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
    },
  ],

  actions: [],

  navigation: [
    {
      section: "Administration",
      label: "Compliance",
      path: "/compliance/exports",
      icon: "ShieldCheck",
    },
  ],
});
