import { useI18n } from "@justerp/engine";
import type { JSX } from "react";
import { PrintControls } from "./PrintControls.js";
import { createPrintingClient, type PrintBatch } from "./printingApi.js";
import { usePrint } from "./usePrint.js";

export interface PrintBatchButtonProps {
  /** Entity key of the documents, e.g. `crm.Customer`. */
  entity: string;
  /** Document ids to print (at most 500; split larger selections). */
  documentIds: string[];
  /** `combined` (one PDF) or `zip` (one PDF per document). */
  mode?: "combined" | "zip";
}

/**
 * Batch print button (slice 1): many documents into one PDF, or one PDF
 * per document as a ZIP, as a worker job with progress.
 *
 * Queues with 202 immediately, then polls the batch status for a while
 * (toast-style `role="status"` text) and downloads the finished file. Without the
 * notifications module there is no inbox notice — the status line is the
 * notification; with it the worker also sends one best-effort.
 */
export function PrintBatchButton({
  entity,
  documentIds,
  mode = "combined",
}: PrintBatchButtonProps): JSX.Element {
  const { t } = useI18n();
  const print = usePrint<PrintBatch>((batch) => createPrintingClient().getBatch(batch.batch_id));
  const batch = print.current;

  const label =
    print.phase === "failed"
      ? t("printing.jobs.retry")
      : print.phase === "working" && batch !== null
        ? t("printing.jobs.progress", { done: batch.done, total: batch.total })
        : t("printing.jobs.print_documents", { count: documentIds.length });

  return (
    <PrintControls
      name={t("printing.jobs.print_batch", { entity })}
      label={label}
      disabled={documentIds.length === 0}
      state={print}
      onPrint={() =>
        void print.start(() =>
          createPrintingClient().renderBatch({ entity, document_ids: documentIds, mode }),
        )
      }
    />
  );
}
