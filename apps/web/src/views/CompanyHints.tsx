import { callModuleRoute, resourceKeys, useI18n, type SlotProps } from "@justerp/engine";
import { Hints } from "@justerp/ui";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import type { JSX } from "react";

const COMPANY = "core.Company";

interface CompanyHintList {
  hints: { code: string; params: Record<string, string> }[];
}

/** What the documents of a saved company will lack, such as an address or a tax number. */
export function CompanyHints({ documentId, doc }: SlotProps): JSX.Element | null {
  const { t } = useI18n();
  const id = typeof documentId === "string" ? documentId : "";
  const companyId = encodeURIComponent(id);
  const version = (doc as { version?: number } | null | undefined)?.version;
  const query = useQuery({
    // A save gives the document a new version, and maybe other hints.
    queryKey: [...resourceKeys.detail(COMPANY, id), "hints", version],
    queryFn: async () =>
      await callModuleRoute<CompanyHintList>(`/api/v1/companies/${companyId}/hints`),
    enabled: id !== "",
    placeholderData: keepPreviousData,
    retry: false,
  });
  const hints = (query.data?.hints ?? []).map((hint) => t(hint.code, hint.params));
  return <Hints title={t("company.hint.title")} hints={hints} />;
}
