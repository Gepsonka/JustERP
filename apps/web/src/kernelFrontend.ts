import { defineFrontendModule } from "@justerp/engine";
import { CompanyHints } from "./views/CompanyHints.js";
import { CountryField } from "./views/CountryField.js";
import { TaxProviderField } from "./views/TaxProviderField.js";
import { TimeZoneField } from "./views/TimeZoneField.js";

/** Kernel-owned frontend extensions (not a module: never in the catalog). */
export const kernelFrontendModule = defineFrontendModule({
  name: "core",
  widgets: {
    "core.Company.country": CountryField,
    "core.Company.time_zone": TimeZoneField,
    "core.TaxSettings.provider": TaxProviderField,
  },
  slots: {
    "core.Company.form.notices": CompanyHints,
  },
});
