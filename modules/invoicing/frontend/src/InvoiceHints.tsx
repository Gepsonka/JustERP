import { resourceKeys, useI18n, type SlotProps } from "@justerp/engine";
import { Hints } from "@justerp/ui";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import type { JSX } from "react";
import { fetchDraftHints } from "./invoicingApi.js";

const SALES_INVOICE = "invoicing.SalesInvoice";

/** What a sales invoice draft still lacks; nothing once it is submitted. */
export function InvoiceHints({ documentId, doc, docstatus }: SlotProps): JSX.Element | null {
  const { t } = useI18n();
  const id = typeof documentId === "string" ? documentId : "";
  const draft = docstatus === 0;
  const version = (doc as { version?: number } | null | undefined)?.version;
  const query = useQuery({
    // A save gives the document a new version, and maybe other hints.
    queryKey: [...resourceKeys.detail(SALES_INVOICE, id), "hints", version],
    queryFn: async () => await fetchDraftHints(id),
    enabled: draft && id !== "",
    placeholderData: keepPreviousData,
    retry: false,
  });
  if (!draft) return null;
  const hints = (query.data?.hints ?? []).map((hint) => t(hint.code, hint.params));
  return <Hints title={t("invoicing.hint.title")} hints={hints} />;
}
