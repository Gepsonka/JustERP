/**
 * Registers the kernel catalogs with the engine (issue 254). Vite turns the glob into one lazy chunk
 * per language; the engine library itself cannot call `import.meta.glob` because it is also built by
 * esbuild into the shared modules that runtime-loaded bundles import (issue 67).
 */
import { registerKernelCatalogs, type CatalogLoader } from "@justerp/engine";

registerKernelCatalogs(
  import.meta.glob("../../../../packages/erp-core/src/erp_core/i18n/catalogs/*.json") as Record<
    string,
    CatalogLoader
  >,
);
