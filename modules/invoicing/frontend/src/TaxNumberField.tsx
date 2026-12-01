import { callModuleRoute, useI18n, type WidgetProps } from "@justerp/engine";
import { DataWidget } from "@justerp/ui";
import { useQuery } from "@tanstack/react-query";
import type { JSX } from "react";

interface CountryPack {
  defaults: { code: string; name: string; tax_id_label: string; tax_id_hint?: string | null };
  available: boolean;
}

interface CountryList {
  countries: CountryPack[];
}

/** Party tax-number input with the active country pack's label and hint. */
export function TaxNumberField(props: WidgetProps): JSX.Element {
  const { language } = useI18n();
  const query = useQuery({
    queryKey: ["countries", language],
    queryFn: async () => await callModuleRoute<CountryList>("/api/v1/countries"),
    retry: false,
    staleTime: 60_000,
  });
  // The server validates only an explicit party country: attach the pack
  // label/hint to that field's value, never to the seller's tax country.
  const rawCountry = props.formValues?.party_country ?? "";
  const country = typeof rawCountry === "string" ? rawCountry.toUpperCase() : "";
  const pack = (query.data?.countries ?? []).find(
    (item) => item.available && item.defaults.code === country,
  );
  const hint = pack?.defaults.tax_id_hint ?? undefined;
  const def = {
    ...props.def,
    label: pack?.defaults.tax_id_label ?? props.def.label,
    options: hint === undefined ? props.def.options : { ...props.def.options, help: hint },
  };
  return <DataWidget {...props} def={def} />;
}
