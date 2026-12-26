/**
 * "Print" for the rows selected in a list (issue #490): one PDF with all of
 * them, or a ZIP with one PDF each. The worker makes the file, so without PDF
 * printing there is nothing to offer here.
 */
import { useFeature, useI18n, type RowActionSlotProps } from "@justerp/engine";
import { Label, RadioGroup, RadioGroupItem } from "@justerp/ui";
import { type JSX, useId, useRef, useState } from "react";
import { PrintDialog } from "./PrintDialog.js";
import { type BatchMode, createPrintingClient, type PrintBatch } from "./printingApi.js";
import { PrintOpener } from "./PrintOpener.js";
import { useFormatChoices } from "./useFormatChoices.js";
import { usePrint } from "./usePrint.js";

const MODES: readonly BatchMode[] = ["combined", "zip"];

export function PrintBatchButton({ entity, documentIds }: RowActionSlotProps): JSX.Element | null {
  const { available } = useFeature("printing.render");
  if (!available || typeof entity !== "string") return null;
  if (documentIds === undefined || documentIds.length === 0) return null;
  // Another selection starts over: its print is not the one before.
  const selection = [...documentIds].sort().join(" ");
  return (
    <PrintDocuments key={`${entity} ${selection}`} entity={entity} documentIds={documentIds} />
  );
}

function PrintDocuments({
  entity,
  documentIds,
}: {
  entity: string;
  documentIds: string[];
}): JSX.Element | null {
  const { t } = useI18n();
  const choices = useFormatChoices(entity);
  // The button goes away with the selection, and with the page of the list.
  const print = usePrint<PrintBatch>((batch) => createPrintingClient().getBatch(batch.batch_id), {
    outlives: true,
  });
  const [mode, setMode] = useState<BatchMode>("combined");
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const { chosen } = choices;
  const [first] = documentIds;
  if (chosen === undefined || first === undefined) return null;

  const count = documentIds.length;
  const { current } = print;
  const progress =
    print.phase === "working" && current !== null
      ? t("printing.jobs.progress", { done: current.done, total: current.total })
      : print.message;
  return (
    <>
      <PrintOpener
        ref={opener}
        variant="secondary"
        size="sm"
        print={print}
        open={open}
        onClick={() => setOpen(true)}
      />
      {open ? (
        <PrintDialog
          title={t("printing.jobs.print_documents", { count })}
          description={t("printing.jobs.describe_batch", { count })}
          entity={entity}
          documentId={first}
          choices={choices}
          print={{ ...print, message: progress }}
          submitLabel={t(mode === "zip" ? "printing.jobs.download_zip" : "printing.jobs.download")}
          onPrint={() =>
            void print.start(() =>
              createPrintingClient().renderBatch({
                entity,
                document_ids: documentIds,
                mode,
                format_id: chosen.id,
              }),
            )
          }
          onClose={() => setOpen(false)}
          opener={opener}
        >
          {count > 1 ? (
            <ModeChoice
              mode={mode}
              disabled={print.phase === "working"}
              onChange={(next) => {
                setMode(next);
                print.forget();
              }}
            />
          ) : null}
        </PrintDialog>
      ) : null}
    </>
  );
}

function ModeChoice({
  mode,
  disabled,
  onChange,
}: {
  mode: BatchMode;
  disabled: boolean;
  onChange: (mode: BatchMode) => void;
}): JSX.Element {
  const { t } = useI18n();
  const id = useId();
  return (
    <RadioGroup
      aria-label={t("printing.jobs.output")}
      value={mode}
      disabled={disabled}
      onValueChange={(value) => {
        const next = MODES.find((known) => known === value);
        if (next !== undefined) onChange(next);
      }}
    >
      {MODES.map((value) => (
        <div key={value} className="flex items-center gap-2">
          <RadioGroupItem id={`${id}-${value}`} value={value} />
          <Label htmlFor={`${id}-${value}`}>{t(`printing.jobs.output_${value}`)}</Label>
        </div>
      ))}
    </RadioGroup>
  );
}
