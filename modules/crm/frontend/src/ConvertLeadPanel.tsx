import { useFeature, useI18n, type SlotProps } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { ArrowRightLeft } from "lucide-react";
import { useCallback, useEffect, useState, type JSX } from "react";
import { convertLead, fetchLead, type ConvertLeadResult } from "./convertApi.js";

/**
 * Lead conversion panel for the `crm.Lead.form.footer` slot (issue #47).
 * Converts the open lead to an opportunity (plus customer and contact)
 * through `POST /api/v1/m/crm/leads/{id}/convert` and reports what was
 * created; a 409 surfaces as "already converted" with the existing
 * records. Renders nothing for other entities, unsaved documents, or
 * while the `crm.lead_conversion` feature is unavailable.
 */
export function ConvertLeadPanel(props: SlotProps): JSX.Element | null {
  const entity = props.entity;
  const documentId = props.documentId;
  const { available } = useFeature("crm.lead_conversion");
  const { t } = useI18n();
  const [status, setStatus] = useState<string | null>(null);
  const [converted, setConverted] = useState(false);
  const [result, setResult] = useState<ConvertLeadResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (entity !== "crm.Lead" || typeof documentId !== "string") return;
    let cancelled = false;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setStatus(null);
    setConverted(false);
    void fetchLead(documentId)
      .then((lead) => {
        if (cancelled) return;
        setStatus(lead.status);
        setConverted(lead.converted_opportunity !== null);
      })
      .catch(() => {
        if (!cancelled) setStatus(null);
      });
    return () => {
      cancelled = true;
    };
  }, [entity, documentId]);

  const onConvert = useCallback(async () => {
    if (typeof documentId !== "string") return;
    setBusy(true);
    setError(null);
    try {
      const created = await convertLead(documentId);
      setResult(created);
      setConverted(true);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("crm.lead.convert_failed"));
    } finally {
      setBusy(false);
    }
  }, [documentId, t]);

  if (entity !== "crm.Lead" || typeof documentId !== "string") {
    return null;
  }
  if (!available) {
    return null;
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-[15px]">{t("crm.lead.convert_title")}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {converted ? (
          <p className="text-sm text-muted-foreground">
            {result !== null
              ? t("crm.lead.converted", { name: result.opportunity.name })
              : t("crm.lead.converted_simple")}
          </p>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => void onConvert()}
            >
              <ArrowRightLeft className="size-4" aria-hidden="true" />
              {t("crm.lead.convert_action")}
            </Button>
            {status !== null && (
              <span className="text-sm text-muted-foreground">
                {t("crm.lead.status", { status })}
              </span>
            )}
          </div>
        )}
        {error !== null && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
