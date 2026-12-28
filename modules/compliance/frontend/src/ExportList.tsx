import { useI18n, useSessionStore } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { Download, Play, Plus, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState, type JSX } from "react";
import { createComplianceClient, saveDownload, type ExportJob } from "./complianceApi.js";
import { EntitiesLeftOut } from "./EntitiesLeftOut.js";
import { TenantAdminOnly } from "./TenantAdminOnly.js";

function TenantExportList(): JSX.Element {
  const { t } = useI18n();
  const [jobs, setJobs] = useState<ExportJob[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    setError(null);
    try {
      setJobs(await createComplianceClient().listExports());
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    void refresh();
  }, [refresh]);

  async function create(kind: "full" | "subject"): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const job = await createComplianceClient().createExport({ kind });
      await createComplianceClient().runExport(job.id);
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  }

  async function download(job: ExportJob): Promise<void> {
    setError(null);
    try {
      // Full exports mint links, subject exports return the file itself:
      // the client branches on Content-Disposition, the save follows.
      saveDownload(await createComplianceClient().downloadExport(job.id));
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  }

  async function remove(job: ExportJob): Promise<void> {
    setError(null);
    try {
      await createComplianceClient().deleteExport(job.id);
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  }

  async function run(job: ExportJob): Promise<void> {
    setError(null);
    try {
      await createComplianceClient().runExport(job.id);
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-[15px]">
          <ShieldCheck aria-hidden className="size-4" />
          {t("compliance.exports.title")}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="mb-4 flex flex-wrap gap-2">
          <Button disabled={busy} onClick={() => void create("full")}>
            <Plus aria-hidden className="size-4" />
            {t("compliance.exports.create_full")}
          </Button>
          <Button disabled={busy} onClick={() => void refresh()} variant="outline">
            <RefreshCw aria-hidden className="size-4" />
            {t("compliance.exports.refresh")}
          </Button>
        </div>
        {error ? (
          <p role="alert" className="mb-2 text-sm text-destructive">
            {error}
          </p>
        ) : null}
        {jobs === null ? (
          <p className="text-sm text-muted-foreground">{t("compliance.exports.loading")}</p>
        ) : jobs.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("compliance.exports.empty")}</p>
        ) : (
          <ul className="divide-y divide-border">
            {jobs.map((job) => (
              <li key={job.id} className="flex flex-wrap items-center gap-2 py-2">
                <span className="text-sm font-medium">
                  {t(`compliance.exports.kind.${job.kind}` as "compliance.exports.kind.full")}
                </span>
                <span className="text-sm text-muted-foreground">
                  {t(`compliance.exports.status.${job.status}` as "compliance.exports.status.done")}{" "}
                  {job.done_entities}/{job.total_entities}
                </span>
                {job.status === "done" ? (
                  <Button size="sm" variant="outline" onClick={() => void download(job)}>
                    <Download aria-hidden className="size-4" />
                    {t("compliance.exports.download")}
                  </Button>
                ) : null}
                {job.status === "queued" || job.status === "running" ? (
                  <Button size="sm" variant="outline" onClick={() => void run(job)}>
                    <Play aria-hidden className="size-4" />
                    {t("compliance.exports.run")}
                  </Button>
                ) : null}
                <Button size="sm" variant="ghost" onClick={() => void remove(job)}>
                  <Trash2 aria-hidden className="size-4" />
                  {t("compliance.exports.delete")}
                </Button>
                {job.status === "done" ? (
                  <p className="w-full text-sm">
                    <EntitiesLeftOut entities={job.manifest.entities_left_out} />
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * Export list for Administration / Compliance (issue #71).
 *
 * Tenant Admins stage full-tenant and data-subject exports, run them,
 * poll their progress, download the finished files and delete them.
 * Downloads mint short-lived links on demand; one-time links refuse
 * replays with a 409 that surfaces here as "already used".
 */
export function ExportList(): JSX.Element {
  // What the page loaded belongs to one tenant: a switch starts it over.
  return (
    <TenantAdminOnly key={useSessionStore((state) => state.tenantId)}>
      <TenantExportList />
    </TenantAdminOnly>
  );
}
