import type { JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { callModuleRoute, type FieldChoice, type WidgetProps } from "@justerp/engine";
import { SelectWidget } from "@justerp/ui";

interface Country {
  defaults: { code: string; name: string };
  available: boolean;
}

interface CountryList {
  countries: Country[];
}

/** Company country picker fed by the kernel country-pack catalog. */
export function CountryField(props: WidgetProps): JSX.Element {
  const query = useQuery({
    queryKey: ["countries"],
    queryFn: async () => (await callModuleRoute("/api/v1/countries")) as CountryList,
    retry: false,
    staleTime: 60_000,
  });
  const current = typeof props.value === "string" ? props.value.toUpperCase() : "";
  const choices: FieldChoice[] = (query.data?.countries ?? []).map((item) => ({
    value: item.defaults.code,
    label: item.defaults.name,
  }));
  const values = choices.map((choice) => (typeof choice === "string" ? choice : choice.value));
  if (current !== "" && !values.includes(current)) {
    choices.push({ value: current, label: current });
  }
  return (
    <SelectWidget {...props} def={{ ...props.def, options: { ...props.def.options, choices } }} />
  );
}
