import { useEffect, useState, type JSX } from "react";
import { callModuleRoute, type WidgetProps } from "@justerp/engine";
import { DataWidget } from "@justerp/ui";

interface CountryPack {
  defaults: { code: string; name: string; tax_id_label: string; tax_id_hint?: string | null };
  available: boolean;
}

interface CountryList {
  countries: CountryPack[];
}

/** Party tax-number input with the active country pack's label and hint. */
export function TaxNumberField(props: WidgetProps): JSX.Element {
  const [countries, setCountries] = useState<CountryPack[]>([]);
  useEffect(() => {
    let cancelled = false;
    void callModuleRoute("/api/v1/countries")
      .then((payload) => {
        if (!cancelled) setCountries((payload as CountryList).countries ?? []);
      })
      .catch(() => {
        if (!cancelled) setCountries([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);
  const country =
    typeof props.formValues?.["tax_country"] === "string"
      ? String(props.formValues["tax_country"]).toUpperCase()
      : "";
  const pack = countries.find((item) => item.available && item.defaults.code === country);
  return (
    <div className="flex flex-col gap-1">
      <DataWidget
        {...props}
        def={{ ...props.def, label: pack?.defaults.tax_id_label ?? props.def.label }}
      />
      {pack?.defaults.tax_id_hint ? (
        <p className="text-xs text-muted-foreground">{pack.defaults.tax_id_hint}</p>
      ) : null}
    </div>
  );
}
