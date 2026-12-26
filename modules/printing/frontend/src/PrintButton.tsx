import { useI18n } from "@justerp/engine";
import { type JSX, useEffect, useState } from "react";
import { PrintControls } from "./PrintControls.js";
import {
  createPrintingClient,
  PrintingApiError,
  type PrintFormat,
  type PrintJob,
} from "./printingApi.js";
import { usePrint } from "./usePrint.js";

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
 * downloads the finished PDF. While the job runs the button shows its
 * status. A failure names the cause; a print that is still not ready after
 * a while is no longer asked about, and the button says so.
 */
export function PrintButton({ entity, documentId, formatId }: PrintButtonProps): JSX.Element {
  const { t } = useI18n();
  const [formats, setFormats] = useState<PrintFormat[] | null>(null);
  const print = usePrint<PrintJob>((job) => createPrintingClient().getJob(job.job_id));

  useEffect(() => {
    let cancelled = false;
    createPrintingClient()
      .listFormats(entity)
      .then((rows) => {
        if (!cancelled) setFormats(rows.filter((row) => !row.disabled));
      })
      // Not a reason to block the button: printing asks once more and says what is wrong.
      .catch(() => {
        if (!cancelled) setFormats(null);
      });
    return () => {
      cancelled = true;
    };
  }, [entity]);

  async function queue(): Promise<PrintJob> {
    const client = createPrintingClient();
    let target = formatId;
    if (target === undefined) {
      const usable = formats ?? (await client.listFormats(entity)).filter((row) => !row.disabled);
      target = (usable.find((row) => row.is_default) ?? usable[0])?.id;
    }
    if (target === undefined) throw new PrintingApiError(404, t("printing.jobs.no_format"));
    return client.renderDocument(target, entity, documentId);
  }

  const label =
    print.phase === "failed"
      ? t("printing.jobs.retry")
      : print.phase === "working"
        ? t("printing.jobs.working")
        : t("printing.jobs.print");

  return (
    <PrintControls
      name={t("printing.jobs.print_entity", { entity })}
      label={label}
      disabled={formatId === undefined && formats?.length === 0}
      state={print}
      onPrint={() => void print.start(queue)}
    />
  );
}
