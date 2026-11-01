import { useState } from "react";
import type { JSX } from "react";
import { FileJson } from "lucide-react";
import { useI18n } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { createComplianceClient } from "./complianceApi.js";

/**
 * Data-subject request screen (issue #71): one record, its child rows and
 * the rows that link to it, permission-checked as the caller, downloaded
 * as JSON. Larger histories belong to a full tenant export.
 */
export function SubjectRequest(): JSX.Element {
  const { t } = useI18n();
  const [entity, setEntity] = useState("crm.Contact");
  const [documentId, setDocumentId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);

  async function exportSubject(): Promise<void> {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const client = createComplianceClient();
      const job = await client.createExport({
        kind: "subject",
        entity: entity.trim(),
        document_id: documentId.trim(),
      });
      const finished = await client.runExport(job.id);
      setDone(finished.id);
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
          <FileJson aria-hidden className="size-4" />
          {t("compliance.subject.title")}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="grid gap-3 sm:grid-cols-2">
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
        </div>
        <div className="mt-3">
          <Button
            disabled={busy || documentId.trim().length === 0}
            onClick={() => void exportSubject()}
          >
            {t("compliance.subject.export")}
          </Button>
        </div>
        {error ? (
          <p role="alert" className="mt-2 text-sm text-destructive">
            {error}
          </p>
        ) : null}
        {done !== null ? (
          <p role="status" className="mt-2 text-sm">
            {done}
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}
