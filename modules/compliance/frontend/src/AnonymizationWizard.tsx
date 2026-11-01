import { useState } from "react";
import type { JSX } from "react";
import { ShieldAlert } from "lucide-react";
import { useI18n } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import {
  createComplianceClient,
  type AnonymizationRun,
  type AnonymizationScope,
} from "./complianceApi.js";

/**
 * Anonymization wizard for Administration / Compliance (issue #71).
 *
 * Scope, then dry-run preview (counts per entity and field), then execute
 * behind the typed confirmation shown with the preview. Execute is
 * irreversible: the service replaces every previewed value with a fixed
 * marker and scrubs the audit diffs, and every run is audited.
 */
export function AnonymizationWizard(): JSX.Element {
  const { t } = useI18n();
  const [kind, setKind] = useState<AnonymizationScope["kind"]>("document");
  const [entity, setEntity] = useState("crm.Contact");
  const [documentId, setDocumentId] = useState("");
  const [filters, setFilters] = useState("");
  const [includeAttachments, setIncludeAttachments] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [run, setRun] = useState<AnonymizationRun | null>(null);
  const [result, setResult] = useState<AnonymizationRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function preview(): Promise<void> {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const scope: AnonymizationScope = { kind, entity, include_attachments: includeAttachments };
      if (documentId.trim().length > 0) scope.document_id = documentId.trim();
      if (filters.trim().length > 0) scope.filters = filters.trim();
      const created = await createComplianceClient().previewAnonymization(scope);
      setRun(created);
      setConfirmation("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  }

  async function execute(): Promise<void> {
    if (run === null) return;
    setBusy(true);
    setError(null);
    try {
      const finished = await createComplianceClient().executeAnonymization(run.id, confirmation);
      setResult(finished);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-[15px]">
          <ShieldAlert aria-hidden className="size-4" />
          {t("compliance.anonymization.title")}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-sm">
            {t("compliance.anonymization.scope")}
            <select
              aria-label={t("compliance.anonymization.scope")}
              className="mt-1 block w-full rounded border p-2"
              value={kind}
              onChange={(event) => setKind(event.target.value as AnonymizationScope["kind"])}
            >
              <option value="document">{t("compliance.anonymization.scope.document")}</option>
              <option value="entity">{t("compliance.anonymization.scope.entity")}</option>
              <option value="subject">{t("compliance.anonymization.scope.subject")}</option>
            </select>
          </label>
          <label className="text-sm">
            Entity
            <input
              aria-label="Entity"
              className="mt-1 block w-full rounded border p-2"
              value={entity}
              onChange={(event) => setEntity(event.target.value)}
            />
          </label>
          <label className="text-sm">
            Document ID
            <input
              aria-label="Document ID"
              className="mt-1 block w-full rounded border p-2"
              value={documentId}
              onChange={(event) => setDocumentId(event.target.value)}
            />
          </label>
          <label className="text-sm">
            Filters
            <input
              aria-label="Filters"
              className="mt-1 block w-full rounded border p-2"
              value={filters}
              onChange={(event) => setFilters(event.target.value)}
            />
          </label>
        </div>
        <label className="mt-3 flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={includeAttachments}
            onChange={(event) => setIncludeAttachments(event.target.checked)}
          />
          {t("compliance.anonymization.include_attachments")}
        </label>
        <div className="mt-3">
          <Button disabled={busy} onClick={() => void preview()}>
            {t("compliance.anonymization.preview")}
          </Button>
        </div>
        {error ? (
          <p role="alert" className="mt-2 text-sm text-destructive">
            {error}
          </p>
        ) : null}
        {run !== null ? (
          <div className="mt-4 rounded border p-3">
            <p className="text-sm">
              {run.preview.total_rows} rows in {Object.keys(run.preview.entities).length} entities
            </p>
            <ul className="mt-1 list-disc pl-5 text-sm">
              {Object.entries(run.preview.entities).map(([name, counts]) => (
                <li key={name}>
                  {name}: {counts.rows} rows, {Object.keys(counts.fields).length} fields
                </li>
              ))}
            </ul>
            <label className="mt-3 block text-sm">
              {t("compliance.anonymization.confirmation", { phrase: run.confirmation ?? "" })}
              <input
                aria-label={t("compliance.anonymization.confirmation", {
                  phrase: run.confirmation ?? "",
                })}
                className="mt-1 block w-full rounded border p-2"
                value={confirmation}
                onChange={(event) => setConfirmation(event.target.value)}
              />
            </label>
            <div className="mt-3">
              <Button disabled={busy} variant="destructive" onClick={() => void execute()}>
                {t("compliance.anonymization.execute")}
              </Button>
            </div>
          </div>
        ) : null}
        {result !== null ? (
          <p role="status" className="mt-2 text-sm">
            {result.status}: {JSON.stringify(result.result)}
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}
