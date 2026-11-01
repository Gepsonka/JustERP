import type { JSX } from "react";
import { useEffect, useState } from "react";
import { Printer } from "lucide-react";
import { Button } from "@justerp/ui";
import {
  createPrintingClient,
  PrintingApiError,
  type PrintFormat,
  type PrintJob,
} from "./printingApi.js";

function jobErrorMessage(caught: unknown): string {
  if (caught instanceof PrintingApiError) return caught.message;
  return caught instanceof Error ? caught.message : "Print failed";
}

export interface PrintButtonProps {
  /** Entity key of the document, e.g. `crm.Customer`. */
  entity: string;
  /** Document id to print. */
  documentId: string;
  /** Optional format id; defaults to the entity's default format. */
  formatId?: string;
}

/**
 * Print button for entity forms (issue #51).
 *
 * Entity owners wire it through their own frontend module's `actions`
 * (printing cannot reference another module's entity; see the module
 * authoring guide):
 *
 * ```tsx
 * import { PrintButton } from "@justerp/module-printing";
 *
 * defineFrontendModule({
 *   name: "crm",
 *   actions: [{
 *     entity: "crm.Customer",
 *     label: "Print",
 *     placement: "form.menu",
 *     feature: "printing.render",
 *     run: (doc, api) => api.openDialog("printing.Print", { customer: ... }),
 *   }],
 * });
 * ```
 *
 * Renders the document through the worker (`printing.render_pdf`) and
 * downloads the finished PDF. While the job runs the button shows the
 * job status; failures name the cause instead of failing silently.
 */
export function PrintButton({ entity, documentId, formatId }: PrintButtonProps): JSX.Element {
  const [formats, setFormats] = useState<PrintFormat[] | null>(null);
  const [chosen, setChosen] = useState<string | null>(formatId ?? null);
  const [job, setJob] = useState<PrintJob | null>(null);
  const [phase, setPhase] = useState<"idle" | "working" | "failed">("idle");
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load(): Promise<void> {
      try {
        const rows = await createPrintingClient().listFormats(entity);
        if (cancelled) return;
        const usable = rows.filter((row) => !row.disabled);
        setFormats(usable);
        if (chosen === null) {
          const fallback = usable.find((row) => row.is_default) ?? usable[0] ?? null;
          setChosen(fallback?.id ?? null);
        }
      } catch (caught) {
        if (!cancelled) {
          setFormats([]);
          setMessage(jobErrorMessage(caught));
          setPhase("failed");
        }
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [entity, chosen]);

  async function pollUntilDone(
    client: ReturnType<typeof createPrintingClient>,
    id: string,
  ): Promise<PrintJob> {
    for (let attempt = 0; attempt < 30; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      const current = await client.getJob(id);
      if (current.status === "done" || current.status === "failed") return current;
    }
    throw new Error("Print is taking too long — check the job status and try again.");
  }

  async function onPrint(): Promise<void> {
    setPhase("working");
    setMessage(null);
    setJob(null);
    try {
      const client = createPrintingClient();
      const target = chosen ?? (await client.listFormats(entity)).find((row) => !row.disabled)?.id;
      if (!target) throw new Error(`No enabled print format for ${entity}.`);
      const started = await client.renderDocument(target, entity, documentId);
      setJob(started);
      const finished = await pollUntilDone(client, started.job_id);
      setJob(finished);
      if (finished.status === "failed") {
        setPhase("failed");
        setMessage(finished.error ?? "The print job failed.");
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
      } else {
        setMessage("The PDF is ready but no download link was issued.");
      }
    } catch (caught) {
      setPhase("failed");
      setMessage(jobErrorMessage(caught));
    }
  }

  const busy = phase === "working";
  const label =
    phase === "failed"
      ? "Print failed — retry"
      : job !== null && busy
        ? `Printing… (${job.status})`
        : "Print";

  return (
    <span className="inline-flex flex-col gap-1">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={busy || (formats !== null && chosen === null)}
        onClick={() => void onPrint()}
        aria-label={`Print ${entity}`}
      >
        <Printer size={16} aria-hidden />
        {label}
      </Button>
      {message !== null ? (
        <span
          role={phase === "failed" ? "alert" : "status"}
          className="text-xs text-muted-foreground"
        >
          {message}
        </span>
      ) : null}
    </span>
  );
}
