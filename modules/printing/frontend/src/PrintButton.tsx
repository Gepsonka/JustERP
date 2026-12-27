/**
 * "Print" on every document (issue #490). It shows only where the record type
 * has a format in use and the person may print the document; no module has to
 * know about printing.
 */
import { useFeature, useI18n, type RecordActionSlotProps } from "@justerp/engine";
import { type JSX, useRef, useState } from "react";
import { printPage } from "./browserPrint.js";
import { PrintDialog } from "./PrintDialog.js";
import { createPrintingClient, type PrintJob } from "./printingApi.js";
import { PrintOpener } from "./PrintOpener.js";
import { useFormatChoices } from "./useFormatChoices.js";
import { usePrint } from "./usePrint.js";

export function PrintButton({ entity, documentId }: RecordActionSlotProps): JSX.Element | null {
  if (typeof entity !== "string" || typeof documentId !== "string") return null;
  // Another document starts over: its print is not the one before.
  return <PrintDocument key={`${entity}/${documentId}`} entity={entity} documentId={documentId} />;
}

function PrintDocument({
  entity,
  documentId,
}: {
  entity: string;
  documentId: string;
}): JSX.Element | null {
  const { t } = useI18n();
  // Without a PDF backend or file storage the browser prints the same page.
  const pdf = useFeature("printing.render").available;
  const choices = useFormatChoices(entity, documentId);
  const print = usePrint<PrintJob>((job) => createPrintingClient().getJob(job.job_id));
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const { chosen } = choices;
  if (chosen === undefined) return null;

  function start(formatId: string): void {
    const client = createPrintingClient();
    if (pdf) {
      void print.start(() => client.renderDocument(formatId, entity, documentId));
      return;
    }
    void print.hand(async () => {
      const page = await client.formatHtml(formatId, { entity, document_id: documentId });
      await printPage(page.html);
    });
  }

  return (
    <>
      <PrintOpener
        ref={opener}
        variant="outline"
        print={print}
        open={open}
        onClick={() => setOpen(true)}
      />
      {open ? (
        <PrintDialog
          title={t("printing.jobs.print")}
          description={t(pdf ? "printing.jobs.describe_pdf" : "printing.jobs.describe_browser")}
          entity={entity}
          documentId={documentId}
          choices={choices}
          print={print}
          submitLabel={t(pdf ? "printing.jobs.download" : "printing.jobs.browser")}
          onPrint={() => start(chosen.id)}
          onClose={() => setOpen(false)}
          opener={opener}
        />
      ) : null}
    </>
  );
}
