/**
 * Export dialog (issue #52): columns checklist, format choice, the list's
 * current filters shown read-only, then start and download. Exports run
 * through the list's permission checks on the server; a 403 surfaces here
 * as an inline error because the client carries no rights signal.
 */
import { ApiError } from "@justerp/engine";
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
import { downloadExport, useStartExport, useTransferJob, saveDownloadedFile } from "./transfer.js";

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

function errorMessage(error: unknown): string {
  if (error instanceof ApiError && error.isForbidden()) {
    return "You don't have permission to export these records.";
  }
  return error instanceof Error ? error.message : "Export failed — please retry.";
}

export function ExportDialog({
  entity,
  entityLabel,
  columns,
  filters,
  orderBy,
  open,
  onOpenChange,
}: ExportDialogProps): JSX.Element {
  const [selected, setSelected] = useState<string[] | null>(null);
  const [format, setFormat] = useState<"csv" | "xlsx">("csv");
  const [jobId, setJobId] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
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

  async function handleExport(): Promise<void> {
    setDownloadError(null);
    const result = await start.mutateAsync({
      columns: checked,
      filters: filters ?? null,
      orderBy: orderBy ?? null,
      format,
    });
    setJobId(result.job_id);
  }

  async function handleDownload(id: string): Promise<void> {
    setDownloading(true);
    setDownloadError(null);
    try {
      const file = await downloadExport(entity, id);
      const url = saveDownloadedFile(file.blob, file.filename);
      window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
    } catch (error) {
      setDownloadError(errorMessage(error));
    } finally {
      setDownloading(false);
    }
  }

  const filterCount = filters === undefined ? 0 : Object.keys(filters).length;
  // The explicit check lets TypeScript narrow `start.data` through the `done` alias below.
  // eslint-disable-next-line @typescript-eslint/prefer-optional-chain
  const done = start.data !== undefined && start.data.status === "done";
  const liveJob = jobQuery.data;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Export {entityLabel}</DialogTitle>
          <DialogDescription>
            {filterCount > 0
              ? `Exports ${filterCount} active filter${filterCount === 1 ? "" : "s"} in the current order.`
              : "Exports the list in the current order."}{" "}
            Formula starters are neutralized so spreadsheets never execute cell values.
          </DialogDescription>
        </DialogHeader>

        {!done ? (
          <>
            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">Columns</legend>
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
            </fieldset>

            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">Format</legend>
              <RadioGroup
                value={format}
                onValueChange={(value) => setFormat(value === "xlsx" ? "xlsx" : "csv")}
                className="flex gap-4"
              >
                <div className="flex items-center gap-2">
                  <RadioGroupItem id="export-csv" value="csv" />
                  <Label htmlFor="export-csv">CSV</Label>
                </div>
                <div className="flex items-center gap-2">
                  <RadioGroupItem id="export-xlsx" value="xlsx" />
                  <Label htmlFor="export-xlsx">XLSX</Label>
                </div>
              </RadioGroup>
            </fieldset>

            {start.isError ? (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(start.error)}
              </p>
            ) : null}
          </>
        ) : (
          <div aria-live="polite" className="flex flex-col gap-2">
            <p className="text-sm">
              Exported {start.data.summary.rows} row{start.data.summary.rows === 1 ? "" : "s"} as{" "}
              {start.data.summary.format.toUpperCase()}.
            </p>
            {start.data.summary.truncated ? (
              <p role="note" className="text-sm text-muted-foreground">
                The export hit the row cap — narrow the filters and export again for the rest.
              </p>
            ) : null}
            {liveJob !== undefined && liveJob.status !== "done" ? (
              <p className="text-sm text-muted-foreground">Finishing… ({liveJob.status})</p>
            ) : null}
            {downloadError !== null ? (
              <p role="alert" className="text-sm text-destructive">
                {downloadError}
              </p>
            ) : null}
          </div>
        )}

        <DialogFooter>
          {!done ? (
            <Button type="button" onClick={() => void handleExport()} disabled={start.isPending}>
              {start.isPending ? (
                <>
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  Exporting…
                </>
              ) : (
                <>
                  <Download className="size-4" aria-hidden="true" />
                  Export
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
                  Preparing…
                </>
              ) : (
                <>
                  <Download className="size-4" aria-hidden="true" />
                  Download file
                </>
              )}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
