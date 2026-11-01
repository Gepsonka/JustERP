import { registerKernelCatalogs, type CatalogLoader } from "../src/i18n/catalog.js";

// Vitest runs through Vite, so the glob works here (the library itself must not use it).
registerKernelCatalogs(
  import.meta.glob("../../erp-core/src/erp_core/i18n/catalogs/*.json") as Record<
    string,
    CatalogLoader
  >,
);
