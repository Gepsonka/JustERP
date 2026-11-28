import type { JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { callModuleRoute, useI18n, type FieldChoice, type WidgetProps } from "@justerp/engine";
import { DataWidget, SelectWidget } from "@justerp/ui";
import { ISO_COUNTRIES } from "./isoCountries.js";

interface Country {
  defaults: { code: string; name: string; locale: string };
  available: boolean;
}

interface CountryList {
  countries: Country[];
}

function regionName(code: string, language: string, fallbackLocale?: string): string {
  for (const candidate of [language, fallbackLocale]) {
    if (candidate === undefined || candidate === "") continue;
    try {
      return new Intl.DisplayNames([candidate], { type: "region" }).of(code) ?? code;
    } catch {
      // Try the pack's own locale next, then the code itself.
    }
  }
  return code;
}

/** Company country picker: pack countries first, free text when none exist. */
export function CountryField(props: WidgetProps): JSX.Element {
  const { t, language } = useI18n();
  const query = useQuery({
    queryKey: ["countries", language],
    queryFn: async () => (await callModuleRoute("/api/v1/countries")) as CountryList,
    retry: false,
    staleTime: 60_000,
  });
  const packs = (query.data?.countries ?? []).filter((item) => item.available);
  if (!query.isSuccess || packs.length === 0) {
    // No pack in this build/tenant: the backend still accepts any ISO code.
    return <DataWidget {...props} />;
  }
  const current = typeof props.value === "string" ? props.value.toUpperCase() : "";
  const byCode = new Map(packs.map((item) => [item.defaults.code, item]));
  const codes = new Set([...ISO_COUNTRIES, ...byCode.keys()]);
  if (current !== "") codes.add(current);
  const choices: FieldChoice[] = [...codes]
    .map((code) => {
      const pack = byCode.get(code);
      const name = regionName(code, language, pack?.defaults.locale);
      return {
        value: code,
        label: pack === undefined ? name : `${name} · ${t("country.pack_badge")}`,
      };
    })
    .sort((left, right) => {
      const leftPack = byCode.has(String(left.value)) ? 0 : 1;
      const rightPack = byCode.has(String(right.value)) ? 0 : 1;
      return leftPack - rightPack || left.label.localeCompare(right.label, language);
    });
  return (
    <SelectWidget {...props} def={{ ...props.def, options: { ...props.def.options, choices } }} />
  );
}
