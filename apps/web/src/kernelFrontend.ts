import { defineFrontendModule } from "@justerp/engine";
import { TaxProviderField } from "./views/TaxProviderField.js";

/** Kernel-owned frontend extensions (not a module: never in the catalog). */
export const kernelFrontendModule = defineFrontendModule({
  name: "core",
  widgets: {
    "core.TaxSettings.provider": TaxProviderField,
  },
});
