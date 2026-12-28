import { useI18n, useSessionStore } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle, Input, Label } from "@justerp/ui";
import { FileJson } from "lucide-react";
import { useRef, useState, type JSX } from "react";
import {
  createComplianceClient,
  recordName,
  saveDownload,
  type ExportJob,
} from "./complianceApi.js";
import { EntitiesLeftOut } from "./EntitiesLeftOut.js";
import { TenantAdminOnly } from "./TenantAdminOnly.js";

function TenantSubjectRequest(): JSX.Element {
  const { t } = useI18n();
  const [entity, setEntity] = useState("");
  const [documentId, setDocumentId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<ExportJob | null>(null);
  // Which record the page shows: an answer for an earlier one is dropped.
  const shown = useRef(0);

  function scopeChanged(): void {
    shown.current += 1;
    setDone(null);
    setError(null);
  }

  async function exportSubject(): Promise<void> {
    scopeChanged();
    const asked = shown.current;
    setBusy(true);
    try {
      const client = createComplianceClient();
      const job = await client.createExport({
        kind: "subject",
        entity: entity.trim(),
        document_id: documentId.trim(),
      });
      const finished = await client.runExport(job.id);
      if (asked === shown.current) setDone(finished);
    } catch (caught) {
      if (asked === shown.current) {
        setError(caught instanceof Error ? caught.message : String(caught));
      }
    } finally {
      setBusy(false);
    }
  }

  async function downloadSubject(): Promise<void> {
    if (done === null) return;
    setError(null);
    try {
      // The subject file returns as an attachment; same branch as the list.
      saveDownload(await createComplianceClient().downloadExport(done.id));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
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
        <div aria-live="polite" role="status" className="sr-only">
          {done?.id ?? ""}
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <Label htmlFor="compliance-subject-entity">{t("compliance.subject.entity")}</Label>
            <Input
              id="compliance-subject-entity"
              value={entity}
              placeholder={t("compliance.subject.entity_placeholder")}
              onChange={(event) => {
                setEntity(event.target.value);
                scopeChanged();
              }}
            />
          </div>
          <div>
            <Label htmlFor="compliance-subject-document">
              {t("compliance.subject.document_id")}
            </Label>
            <Input
              id="compliance-subject-document"
              value={documentId}
              placeholder={t("compliance.subject.document_id_placeholder")}
              onChange={(event) => {
                setDocumentId(event.target.value);
                scopeChanged();
              }}
            />
          </div>
        </div>
        <div className="mt-3">
          <Button
            disabled={busy || documentId.trim().length === 0 || entity.trim().length === 0}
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
          <p className="mt-2 text-sm">
            {t("compliance.subject.done", { id: done.id })}{" "}
            {done.record ? (
              <span className="block font-medium">
                {t("compliance.anonymization.record", { record: recordName(done.record) })}
              </span>
            ) : null}
            <EntitiesLeftOut entities={done.manifest.entities_left_out} />
            <Button variant="outline" size="sm" onClick={() => void downloadSubject()}>
              {t("compliance.subject.download")}
            </Button>
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}

/**
 * Data-subject request screen (issue #71): one record, its child rows and
 * the rows that link to it, permission-checked as the caller, downloaded
 * as JSON. Larger histories belong to a full tenant export.
 */
export function SubjectRequest(): JSX.Element {
  // What the page loaded belongs to one tenant: a switch starts it over.
  return (
    <TenantAdminOnly key={useSessionStore((state) => state.tenantId)}>
      <TenantSubjectRequest />
    </TenantAdminOnly>
  );
}
