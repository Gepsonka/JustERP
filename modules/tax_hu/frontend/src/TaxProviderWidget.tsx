import type { JSX } from "react";
import { useI18n, type FieldChoice, type WidgetProps } from "@justerp/engine";
import { SelectWidget } from "@justerp/ui";

const PROVIDERS = ["simple", "hu"] as const;

/**
 * Provider picker for the kernel `core.TaxSettings` singleton (issue #63).
 * The kernel keeps the field as plain data so it never names a module; when
 * this pack is in the build its frontend turns the known codes into a real
 * select. An unknown stored code stays visible instead of being dropped.
 */
export function TaxProviderWidget(props: WidgetProps): JSX.Element {
  const { t } = useI18n();
  const current = typeof props.value === "string" ? props.value.trim() : "";
  const codes = [...PROVIDERS];
  if (current.length > 0 && !codes.includes(current as (typeof PROVIDERS)[number])) {
    codes.push(current as (typeof PROVIDERS)[number]);
  }
  const choices: FieldChoice[] = codes.map((code) => ({
    value: code,
    label:
      code === "simple"
        ? t("tax_hu.provider.simple")
        : code === "hu"
          ? t("tax_hu.provider.hu")
          : code,
  }));
  const def = {
    ...props.def,
    options: { ...props.def.options, choices },
  };
  return <SelectWidget {...props} def={def} />;
}
