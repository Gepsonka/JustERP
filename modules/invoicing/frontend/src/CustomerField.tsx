import { useI18n, useMayRead, type WidgetProps } from "@justerp/engine";
import { LinkWidget, type LinkOption } from "@justerp/ui";
import { type JSX, useRef } from "react";
import { ADDRESS_FIELDS, fetchBillingDetails, searchCustomers } from "./invoicingApi.js";

const FILLED_FIELDS = ["customer", "tax_number", ...ADDRESS_FIELDS] as const;

/**
 * Picks the customer record of a sales invoice. The name, the billing address
 * and the tax number come along at once, so whoever saves sees them first; what
 * the customer before left behind goes in the same moment.
 *
 * Without CRM, or without the right to read customers, there is nothing to pick
 * and the other fields are typed in. A record that is there already can still be
 * taken off.
 */
export function CustomerField(props: WidgetProps): JSX.Element | null {
  const { t } = useI18n();
  const mayRead = useMayRead("crm.Customer");
  const names = useRef(new Map<string, string>());
  const latest = useRef<string | null>(null);
  const { setFormValue } = props;
  const id = typeof props.value === "string" && props.value !== "" ? props.value : null;
  if (id === null && !mayRead) return null;

  async function search(query: string, signal: AbortSignal): Promise<LinkOption[]> {
    const found = await searchCustomers(query, signal);
    for (const hit of found) names.current.set(hit.id, hit.label);
    return found;
  }

  async function pick(value: unknown): Promise<void> {
    const picked = typeof value === "string" && value !== "" ? value : null;
    latest.current = picked;
    props.onChange(picked);
    if (picked === null || picked === id || setFormValue === undefined) return;
    for (const field of FILLED_FIELDS) setFormValue(field, null);
    setFormValue("customer", names.current.get(picked) ?? null);
    const details = await fetchBillingDetails(picked).catch(() => null);
    // Another customer was picked meanwhile, or the record cannot be read.
    if (details === null || latest.current !== picked) return;
    // With a party country the tax number decides the tax: a hint names it instead.
    const decidesTax = Boolean(props.formValues?.party_country);
    for (const field of FILLED_FIELDS) {
      if (field !== "tax_number" || !decidesTax) setFormValue(field, details[field]);
    }
  }

  const def = { ...props.def, type: "link", label: t("invoicing.customer.record") };
  return (
    <LinkWidget
      {...props}
      def={def}
      onChange={(value) => void pick(value)}
      onSearch={search}
      loadLabel={async (customerId) =>
        (await fetchBillingDetails(customerId).catch(() => null))?.customer ?? null
      }
    />
  );
}
