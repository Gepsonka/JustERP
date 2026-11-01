import type { JSX } from "react";
import { useState } from "react";
import { Printer } from "lucide-react";
import { Button } from "@justerp/ui";
import { createPrintingClient, PrintingApiError, type PrintBatch } from "./printingApi.js";

function batchErrorMessage(caught: unknown): string {
  if (caught instanceof PrintingApiError) return caught.message;
  return caught instanceof Error ? caught.message : "Batch print failed";
}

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
 * Queues with 202 immediately, then polls the batch status (toast-style
 * `role="status"` text) and downloads the finished file. Without the
 * notifications module there is no inbox notice — the status line is the
 * notification; with it the worker also sends one best-effort.
 */
export function PrintBatchButton({
  entity,
  documentIds,
  mode = "combined",
}: PrintBatchButtonProps): JSX.Element {
  const [batch, setBatch] = useState<PrintBatch | null>(null);
  const [phase, setPhase] = useState<"idle" | "working" | "failed">("idle");
  const [message, setMessage] = useState<string | null>(null);

  async function pollUntilDone(
    client: ReturnType<typeof createPrintingClient>,
    id: string,
  ): Promise<PrintBatch> {
    for (let attempt = 0; attempt < 60; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      const current = await client.getBatch(id);
      setBatch(current);
      if (current.status === "done" || current.status === "failed") return current;
    }
    throw new Error("Batch print is taking too long — check the batch status and try again.");
  }

  async function onPrint(): Promise<void> {
    setPhase("working");
    setMessage(null);
    setBatch(null);
    try {
      const client = createPrintingClient();
      const started = await client.renderBatch({ entity, document_ids: documentIds, mode });
      setBatch(started);
      const finished = await pollUntilDone(client, started.batch_id);
      if (finished.status === "failed") {
        setPhase("failed");
        setMessage(finished.error ?? "The batch print failed.");
        return;
      }
      setPhase("idle");
      if (finished.download_url) {
        const anchor = document.createElement("a");
        anchor.href = finished.download_url;
        anchor.rel = "noopener";
        anchor.download = "";
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        setMessage(
          `Ready: ${finished.done} of ${finished.total} document(s) (${finished.result_mime ?? "file"}).`,
        );
      } else {
        setMessage("The batch is ready but no download link was issued.");
      }
    } catch (caught) {
      setPhase("failed");
      setMessage(batchErrorMessage(caught));
    }
  }

  const busy = phase === "working";
  const label =
    phase === "failed"
      ? "Batch print failed — retry"
      : busy && batch !== null
        ? `Printing… (${batch.done}/${batch.total})`
        : `Print ${documentIds.length} document(s)`;

  return (
    <span className="inline-flex flex-col gap-1">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={busy || documentIds.length === 0}
        onClick={() => void onPrint()}
        aria-label={`Batch print ${entity}`}
      >
        <Printer size={16} aria-hidden />
        {label}
      </Button>
      {message !== null ? (
        <span
          role={phase === "failed" ? "alert" : "status"}
          className="text-muted-foreground text-xs"
        >
          {message}
        </span>
      ) : null}
    </span>
  );
}
