/**
 * Import/export react-query wrappers (issues #52, #223): mutations for the
 * preview, run, and export-start endpoints plus a job-status query.
 */
import {
  ApiError,
  isAnswerMissing,
  MY_FILES_KEY,
  resourceKeys,
  useSessionStore,
  type I18nContextValue,
} from "@justerp/engine";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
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

/** What to say about a file that did not arrive, `refused` being the server's answer if it gave one. */
export function downloadProblem(
  error: unknown,
  t: I18nContextValue["t"],
  refused: (error: ApiError) => string,
): string {
  if (error instanceof ApiError && !isAnswerMissing(error)) return refused(error);
  return t("files.request_failed");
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
 * way, and when none came, the last one stays, and `settled` is false.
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
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }): Promise<MappedPreview> => {
      if (preview === null) throw new Error("an upload is required");
      return previewImportAgain(entity, preview.job.id, mapping, writing, { signal });
    },
  });
  const [last, setLast] = useState<{ of: ImportPreview; answer: MappedPreview } | null>(null);
  const current = suggested ? preview : query.data;
  if (preview !== null && current && last?.answer !== current) {
    setLast({ of: preview, answer: current });
  }
  return {
    data: current ?? (last !== null && last.of === preview ? last.answer : preview),
    error: suggested || query.isFetching ? null : query.error,
    settled: suggested || query.isSuccess,
    retry: () => void query.refetch(),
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
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (options: StartExportVariables): Promise<StartExportResult> =>
      startExport(entity, options),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: MY_FILES_KEY }),
  });
}

/** Download helpers re-exported where the dialogs expect them. */
export { downloadExport, downloadImportErrors };
