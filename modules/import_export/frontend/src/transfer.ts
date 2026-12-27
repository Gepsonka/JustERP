/**
 * Import/export react-query wrappers (issues #52, #223): mutations for the
 * preview, run, and export-start endpoints plus a job-status query.
 * Results download through `saveDownloadedFile`, which anchors a blob
 * URL click so the browser keeps its own download UX (filename, folder).
 */
import { ApiError, resourceKeys, useSessionStore } from "@justerp/engine";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  downloadExport,
  downloadImportErrors,
  exportJob,
  importJob,
  previewImport,
  previewImportAgain,
  runImport,
  startExport,
  transferKeys,
  type ChosenWriting,
  type ImportPreview,
  type MappedPreview,
  type RunImportOptions,
  type RunImportResult,
  type StartExportOptions,
  type StartExportResult,
  type TransferJob,
} from "./transferApi.js";

/** Refused while an anonymization runs: nothing is wrong, only a moment too early. */
export function isAnonymizing(error: unknown): boolean {
  return error instanceof ApiError && error.details?.reason === "anonymizing";
}

/** Import preview upload (multipart CSV/XLSX, no writes on the server). */
export function usePreviewImport(entity: string) {
  return useMutation({
    mutationFn: (file: File): Promise<ImportPreview> => previewImport(entity, file),
  });
}

/**
 * How the upload is read with this mapping and way of writing. The first
 * preview has the answer for the suggested ones. While a new answer is on its
 * way the last one stays, with `isPlaceholderData`.
 */
export function useMappedPreview(
  entity: string,
  preview: ImportPreview | null,
  mapping: Record<string, string | null>,
  writing: ChosenWriting,
) {
  const suggested =
    preview !== null &&
    writing.decimalSign === null &&
    writing.dateOrder === null &&
    Object.entries(preview.suggested_mapping).every(([column, field]) => mapping[column] === field);
  const query = useQuery({
    queryKey: [...transferKeys.job("import", entity, preview?.job.id ?? "none"), mapping, writing],
    enabled: preview !== null && !suggested,
    placeholderData: keepPreviousData,
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }): Promise<MappedPreview> => {
      if (preview === null) throw new Error("an upload is required");
      return previewImportAgain(entity, preview.job.id, mapping, writing, { signal });
    },
  });
  if (suggested) return { data: preview, error: null, settled: true };
  return {
    data: query.data ?? preview,
    error: query.error,
    settled: query.isSuccess && !query.isPlaceholderData,
  };
}

export interface RunImportVariables extends RunImportOptions {
  jobId: string;
}

/** Run a confirmed import; the server applies the single write path. */
export function useRunImport(entity: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ jobId, ...options }: RunImportVariables): Promise<RunImportResult> =>
      runImport(entity, jobId, options),
    // Also after a failure: a lost answer says nothing about the rows.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: resourceKeys.entity(entity) });
    },
  });
}

/**
 * One transfer job's status. Imports and exports finish inline for small
 * files, so callers poll only while the status is pending/running —
 * `refetchInterval` stays off otherwise to avoid pointless traffic.
 */
export function useTransferJob(
  kind: "import" | "export",
  entity: string,
  jobId: string | null,
  options?: { running?: boolean },
) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey:
      jobId === null
        ? [...transferKeys.all, kind, entity, "none"]
        : transferKeys.job(kind, entity, jobId),
    enabled: tenantId !== null && jobId !== null,
    refetchInterval: options?.running === true ? 1_000 : false,
    queryFn: ({ signal }): Promise<TransferJob> => {
      if (jobId === null) throw new Error("transfer job id is required");
      return kind === "import"
        ? importJob(entity, jobId, { signal })
        : exportJob(entity, jobId, { signal });
    },
  });
}

export type StartExportVariables = StartExportOptions;

/** Start an export of the list's current view (finished-file job). */
export function useStartExport(entity: string) {
  return useMutation({
    mutationFn: (options: StartExportVariables): Promise<StartExportResult> =>
      startExport(entity, options),
  });
}

/** Download helpers re-exported where the dialogs expect them. */
export { downloadExport, downloadImportErrors };

/**
 * Save a server result file (error report, finished export). Returns the
 * object URL so the caller can revoke it after the click settles.
 */
export function saveDownloadedFile(blob: Blob, filename: string): string {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  return url;
}
