import { defineFrontendModule } from "@justerp/engine";
import { CountryField } from "./views/CountryField.js";
import { TaxProviderField } from "./views/TaxProviderField.js";

/** Kernel-owned frontend extensions (not a module: never in the catalog). */
export const kernelFrontendModule = defineFrontendModule({
  name: "core",
  widgets: {
    "core.Company.country": CountryField,
    "core.TaxSettings.provider": TaxProviderField,
  },
});
