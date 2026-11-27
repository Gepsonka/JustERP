import type { JSX } from "react";
import { useQuery } from "@tanstack/react-query";
import { callModuleRoute, useI18n, type FieldChoice, type WidgetProps } from "@justerp/engine";
import { SelectWidget } from "@justerp/ui";

interface TaxProvider {
  code: string;
  label: string;
  available: boolean;
  reason?: string | null;
}

interface TaxProvidersResponse {
  providers: TaxProvider[];
}

async function fetchProviders(): Promise<TaxProvidersResponse> {
  return (await callModuleRoute("/api/v1/tax/providers")) as TaxProvidersResponse;
}

/**
 * Kernel-owned provider select for `core.TaxSettings.provider` (issue #63).
 *
 * The list comes from the kernel tax-provider catalog, so a new country pack
 * appears here without any frontend change. While the catalog loads (or if
 * it fails) the built-in provider and the stored code stay selectable, so the
 * settings form never becomes unusable.
 */
export function TaxProviderField(props: WidgetProps): JSX.Element {
  const { t } = useI18n();
  const query = useQuery({
    queryKey: ["tax", "providers"],
    queryFn: fetchProviders,
    retry: false,
    staleTime: 30_000,
  });
  const current = typeof props.value === "string" ? props.value.trim() : "";
  const known = query.data?.providers ?? [];
  const codes = new Set<string>(["simple", ...known.map((item) => item.code)]);
  if (current !== "") codes.add(current);
  const labels = new Map(known.map((item) => [item.code, item.label]));
  const choices: FieldChoice[] = [...codes].map((code) => ({
    value: code,
    label: code === "simple" ? t("tax.provider.simple") : (labels.get(code) ?? code),
  }));
  const def = {
    ...props.def,
    options: { ...props.def.options, choices },
  };
  return (
    <div className="flex flex-col gap-1">
      <SelectWidget {...props} def={def} />
      {query.isError ? (
        <p role="status" className="text-xs text-muted-foreground">
          {t("tax.provider.load_failed")}
        </p>
      ) : null}
    </div>
  );
}
