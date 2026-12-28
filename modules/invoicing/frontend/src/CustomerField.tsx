import { useI18n, useMayRead, type WidgetProps } from "@justerp/engine";
import { LinkWidget, type LinkOption } from "@justerp/ui";
import { type JSX, useEffect, useRef } from "react";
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
 *
 * The answer can come late: the form as it is then decides. Nothing is filled in
 * once the form has another customer, or in a field that the person used meanwhile,
 * also if it is empty again.
 */
export function CustomerField(props: WidgetProps): JSX.Element | null {
  const { t } = useI18n();
  const mayRead = useMayRead("crm.Customer");
  const names = useRef(new Map<string, string>());
  const form = useRef<Record<string, unknown> | undefined>(undefined);
  const typed = useRef(new Set<string>());
  const { setFormValue, formValues } = props;
  useEffect(() => {
    form.current = formValues;
    for (const field of FILLED_FIELDS) if (formValues?.[field]) typed.current.add(field);
    return () => {
      form.current = undefined;
    };
  }, [formValues]);
  const id = typeof props.value === "string" && props.value !== "" ? props.value : null;
  if (id === null && !mayRead) return null;

  async function search(query: string, signal: AbortSignal): Promise<LinkOption[]> {
    const found = await searchCustomers(query, signal);
    for (const hit of found) names.current.set(hit.id, hit.label);
    return found;
  }

  async function pick(value: unknown): Promise<void> {
    const picked = typeof value === "string" && value !== "" ? value : null;
    props.onChange(picked);
    if (picked === null || picked === id || setFormValue === undefined) return;
    // Whoever saves before the answer is there gets the details from the server.
    for (const field of FILLED_FIELDS) setFormValue(field, null, { unknown: true });
    typed.current.clear();
    setFormValue("customer", names.current.get(picked) ?? null);
    const details = await fetchBillingDetails(picked).catch(() => null);
    const now = form.current;
    if (details === null || now?.customer_id !== picked) return;
    for (const field of FILLED_FIELDS) {
      // With a party country the tax number decides the tax: a hint names it instead.
      const decidesTax = field === "tax_number" && Boolean(now.party_country);
      if (!typed.current.has(field) && !decidesTax) setFormValue(field, details[field]);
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
