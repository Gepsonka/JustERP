import { callModuleRoute, settingsKeys, useI18n, type WidgetProps } from "@justerp/engine";
import { DataWidget } from "@justerp/ui";
import { useQuery } from "@tanstack/react-query";
import type { JSX } from "react";

interface BaseCurrency {
  currency: string;
  source: "settings" | "company" | "country_pack" | "default";
  company: string | null;
  ledger_has_entries: boolean;
}

/**
 * Base currency input of Invoice Settings (issue 443). While the field is
 * blank it says which currency is in force and why, and with entries in the
 * ledger what choosing one means, because that choice is final.
 */
export function BaseCurrencyField(props: WidgetProps): JSX.Element {
  const { t } = useI18n();
  const query = useQuery({
    // Below the settings document, so saving it refreshes this too.
    queryKey: [...settingsKeys.document("invoicing.InvoiceSettings"), "base-currency"],
    queryFn: async () => await callModuleRoute<BaseCurrency>("/api/v1/invoicing/base-currency"),
    retry: false,
  });
  const help = query.data === undefined ? [] : explain(query.data, t);
  const def =
    help.length === 0
      ? props.def
      : { ...props.def, options: { ...props.def.options, help: help.join(" ") } };
  return <DataWidget {...props} def={def} />;
}

function explain(base: BaseCurrency, t: ReturnType<typeof useI18n>["t"]): string[] {
  const values = { currency: base.currency, company: base.company ?? "" };
  if (base.source === "settings") {
    return base.ledger_has_entries ? [t("invoicing.base_currency.fixed", values)] : [];
  }
  const inForce = t(`invoicing.base_currency.${base.source}`, values);
  if (!base.ledger_has_entries) return [inForce];
  const open = base.source === "default" ? "entries_open" : "entries_chosen";
  return [inForce, t(`invoicing.base_currency.${open}`, values)];
}
