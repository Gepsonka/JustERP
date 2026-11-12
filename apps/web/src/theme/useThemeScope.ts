import { useMemo, useRef, useState, type RefObject } from "react";
import { useQuery } from "@tanstack/react-query";
import { getApi } from "../app/api.js";
import { themeKeys } from "./queryKeys.js";

export type ThemeScope = { kind: "tenant" } | { kind: "company"; id: string; name: string };

interface ThemeScopeState {
  /** Active scope; company is null for the tenant theme. */
  companyId: string | null;
  scopeKey: string;
  scope: ThemeScope;
  /** Companies the admin can scope a layer to (Tenant Admins hold the Company read grant). */
  companies: { id: string; name: string }[];
  companiesCapped: boolean;
  selectedCompanyName: string | null;
  /** Request a scope change; opens the confirm dialog when `isDirty`. */
  requestScopeChange: (next: string | null) => void;
  /** Pending scope awaiting dirty confirmation, else null. */
  pendingScope: string | null;
  confirmOpen: boolean;
  setConfirmOpen: (open: boolean) => void;
  /** Commit the pending scope change (called from the confirm dialog). */
  confirmScopeChange: () => void;
  scopeSelectRef: RefObject<HTMLButtonElement | null>;
}

/**
 * Tenant/company scope for the theme editor (issue 109, §8).
 *
 * The tenant theme applies to every company; a company layer overrides
 * it for that company's users only. Switching scope never unmounts the
 * editor controls, so keyboard focus stays put; unsaved edits are kept
 * until the admin confirms discarding them. The company list caps at
 * 100 entries (the editor says so when truncated).
 */
export function useThemeScope(
  isAdmin: boolean,
  isDirty: boolean,
  onCommitScope: (companyId: string | null) => void,
): ThemeScopeState {
  const [companyId, setCompanyId] = useState<string | null>(null);
  const [pendingScope, setPendingScope] = useState<{ requested: string | null } | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const scopeSelectRef = useRef<HTMLButtonElement | null>(null);
  const scopeKey = companyId ?? "tenant";

  // Companies the admin can scope a layer to (Tenant Admins hold the
  // Company read grant; anyone else never reaches this page). A failed
  // list hides the scope picker instead of blocking the tenant editor.
  const companiesQuery = useQuery({
    queryKey: themeKeys.editorCompanies,
    queryFn: () => getApi().listDocuments("core.Company", { limit: 100, order_by: "name" }),
    enabled: isAdmin,
    retry: false,
    staleTime: 30_000,
  });
  const companies = useMemo(
    () =>
      (companiesQuery.data?.items ?? [])
        .map((item) => ({
          id: typeof item.id === "string" ? item.id : "",
          name:
            typeof item.company_name === "string" && item.company_name !== ""
              ? item.company_name
              : typeof item.name === "string"
                ? item.name
                : "",
        }))
        .filter((company) => company.id !== "" && company.name !== ""),
    [companiesQuery.data],
  );
  const companiesCapped = (companiesQuery.data?.items ?? []).length >= 100;

  function commitScope(next: string | null): void {
    setCompanyId(next);
    setPendingScope(null);
    setConfirmOpen(false);
    onCommitScope(next);
  }

  function requestScopeChange(next: string | null): void {
    if (next === companyId) return;
    if (!isDirty) {
      commitScope(next);
      return;
    }
    setPendingScope({ requested: next });
    setConfirmOpen(true);
  }

  function confirmScopeChange(): void {
    if (pendingScope !== null) commitScope(pendingScope.requested);
  }

  const selectedCompanyName =
    companyId === null
      ? null
      : (companies.find((company) => company.id === companyId)?.name ?? null);

  return {
    companyId,
    scopeKey,
    scope:
      companyId === null
        ? { kind: "tenant" }
        : { kind: "company", id: companyId, name: selectedCompanyName ?? companyId },
    companies,
    companiesCapped,
    selectedCompanyName,
    requestScopeChange,
    pendingScope: pendingScope === null ? null : pendingScope.requested,
    confirmOpen,
    setConfirmOpen,
    confirmScopeChange,
    scopeSelectRef,
  };
}
