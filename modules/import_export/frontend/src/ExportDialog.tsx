/**
 * Export dialog (issue #52): columns checklist, format choice, the list's
 * current filters shown read-only, then start and download. The server
 * checks the export right at the start and again at the download, where a
 * right lost since reads as 404: the file is gone for this person.
 */
import { ApiError, useI18n, type I18nContextValue } from "@justerp/engine";
import {
  Button,
  Checkbox,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Label,
  RadioGroup,
  RadioGroupItem,
} from "@justerp/ui";
import { Download, Loader2 } from "lucide-react";
import { useEffect, useMemo, useState, type JSX } from "react";
import {
  downloadExport,
  isAnonymizing,
  saveDownloadedFile,
  useStartExport,
  useTransferJob,
} from "./transfer.js";

export interface ExportColumn {
  name: string;
  label: string;
}

export interface ExportDialogProps {
  entity: string;
  entityLabel: string;
  /** The list's current columns (the server defaults to these anyway). */
  columns: ExportColumn[];
  /** The list's current filters, shown read-only. */
  filters?: Record<string, unknown>;
  /** The list's current ordering (`-field` for descending). */
  orderBy?: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

function errorMessage(error: unknown, t: I18nContextValue["t"]): string {
  if (error instanceof ApiError && error.isForbidden()) return t("import_export.export.forbidden");
  if (error instanceof ApiError && error.status === 404) return t("import_export.export.gone");
  if (isAnonymizing(error)) return t("import_export.anonymizing");
  return error instanceof Error ? error.message : t("import_export.export.failed");
}

const FORMATS = [
  { value: "csv", label: "CSV" },
  { value: "xlsx", label: "XLSX" },
] as const;

export function ExportDialog({
  entity,
  entityLabel,
  columns,
  filters,
  orderBy,
  open,
  onOpenChange,
}: ExportDialogProps): JSX.Element {
  const { t } = useI18n();
  const [selected, setSelected] = useState<string[] | null>(null);
  const [format, setFormat] = useState<"csv" | "xlsx">("csv");
  const [jobId, setJobId] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [refused, setRefused] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const start = useStartExport(entity);
  const jobQuery = useTransferJob("export", entity, jobId, {
    running: jobId !== null && !start.data,
  });

  // A fresh selection per opening: the list columns may have changed.
  useEffect(() => {
    if (open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setSelected(null);
      setFormat("csv");
      setJobId(null);
      setDownloadError(null);
      setRefused(false);
      setDownloading(false);
      start.reset();
    }
    // Reset only on open transitions; columns are read at submit time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const checked = useMemo(
    () => selected ?? columns.map((column) => column.name),
    [selected, columns],
  );

  function toggleColumn(name: string, on: boolean): void {
    setSelected((previous) => {
      const base = previous ?? columns.map((column) => column.name);
      return on ? [...base, name] : base.filter((item) => item !== name);
    });
  }

  function handleExport(): void {
    setDownloadError(null);
    setRefused(false);
    start.mutate(
      { columns: checked, filters: filters ?? null, orderBy: orderBy ?? null, format },
      { onSuccess: (result) => setJobId(result.job_id) },
    );
  }

  async function handleDownload(id: string): Promise<void> {
    setDownloading(true);
    setDownloadError(null);
    try {
      const file = await downloadExport(entity, id);
      const url = saveDownloadedFile(file.blob, file.filename);
      window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
    } catch (error) {
      const gone = error instanceof ApiError && error.status === 404;
      setRefused(gone);
      if (!gone) setDownloadError(errorMessage(error, t));
    } finally {
      setDownloading(false);
    }
  }

  const filterCount = filters === undefined ? 0 : Object.keys(filters).length;
  // The explicit check lets TypeScript narrow `start.data` through the `done` alias below.
  // eslint-disable-next-line @typescript-eslint/prefer-optional-chain
  const done = start.data !== undefined && start.data.status === "done";
  const liveJob = jobQuery.data;
  const gone =
    refused ||
    ((liveJob?.status === "done" || liveJob?.status === "expired") && liveJob.available === false);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{t("import_export.export.title", { entity: entityLabel })}</DialogTitle>
          <DialogDescription>
            {filterCount > 0
              ? t("import_export.export.scope_filtered", { count: filterCount })
              : t("import_export.export.scope_all")}{" "}
            {t("import_export.export.formulas")}
          </DialogDescription>
        </DialogHeader>

        {!done ? (
          <>
            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">{t("import_export.export.columns")}</legend>
              <div className="max-h-48 overflow-auto rounded-md border border-border p-2">
                {columns.map((column) => (
                  <div key={column.name} className="flex items-center gap-2 py-1">
                    <Checkbox
                      id={`export-col-${column.name}`}
                      checked={checked.includes(column.name)}
                      onCheckedChange={(on) => toggleColumn(column.name, on === true)}
                    />
                    <Label htmlFor={`export-col-${column.name}`}>{column.label}</Label>
                  </div>
                ))}
              </div>
              {checked.length === 0 ? (
                <p role="alert" className="text-sm text-destructive">
                  {t("import_export.export.no_columns")}
                </p>
              ) : null}
            </fieldset>

            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">{t("import_export.export.format")}</legend>
              <RadioGroup
                value={format}
                onValueChange={(value) => setFormat(value === "xlsx" ? "xlsx" : "csv")}
                className="flex gap-4"
              >
                {FORMATS.map(({ value, label }) => (
                  <div key={value} className="flex items-center gap-2">
                    <RadioGroupItem id={`export-${value}`} value={value} />
                    <Label htmlFor={`export-${value}`}>{label}</Label>
                  </div>
                ))}
              </RadioGroup>
            </fieldset>

            {start.isError ? (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(start.error, t)}
              </p>
            ) : null}
          </>
        ) : (
          <div aria-live="polite" className="flex flex-col gap-2">
            <p className="text-sm">
              {t("import_export.export.done", {
                count: start.data.summary.rows,
                format: start.data.summary.format.toUpperCase(),
              })}
            </p>
            {start.data.summary.truncated ? (
              <p role="note" className="text-sm text-muted-foreground">
                {t("import_export.export.truncated")}
              </p>
            ) : null}
            {liveJob !== undefined && liveJob.status !== "done" && !gone ? (
              <p className="text-sm text-muted-foreground">{t("import_export.export.finishing")}</p>
            ) : null}
            {gone || downloadError !== null ? (
              <p role="alert" className="text-sm text-destructive">
                {gone ? t("import_export.export.gone") : downloadError}
              </p>
            ) : null}
          </div>
        )}

        <DialogFooter>
          {!done || gone ? (
            <Button
              type="button"
              onClick={handleExport}
              disabled={start.isPending || checked.length === 0}
            >
              {start.isPending ? (
                <>
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  {t("import_export.export.exporting")}
                </>
              ) : (
                <>
                  <Download className="size-4" aria-hidden="true" />
                  {gone ? t("import_export.export.again") : t("import_export.export.action")}
                </>
              )}
            </Button>
          ) : (
            <Button
              type="button"
              onClick={() => void handleDownload(start.data.job_id)}
              disabled={downloading}
            >
              {downloading ? (
                <>
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  {t("import_export.export.preparing")}
                </>
              ) : (
                <>
                  <Download className="size-4" aria-hidden="true" />
                  {t("import_export.export.download")}
                </>
              )}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
