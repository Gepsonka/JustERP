import { useI18n } from "@justerp/engine";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  SelectWidget,
} from "@justerp/ui";
import { Printer, RefreshCw } from "lucide-react";
import type { JSX, ReactNode, RefObject } from "react";
import { DocumentPreview } from "./DocumentPreview.js";
import type { FormatChoices } from "./useFormatChoices.js";
import type { Print } from "./usePrint.js";

export interface PrintDialogProps {
  title: string;
  description: string;
  entity: string;
  /** The document the preview shows. */
  documentId: string;
  choices: FormatChoices;
  print: Pick<Print<never>, "phase" | "message" | "checkAgain" | "forget">;
  /** What the button says before anything went wrong. */
  submitLabel: string;
  onPrint: () => void;
  onClose: () => void;
  /** Gets the focus back when the dialog closes. */
  opener: RefObject<HTMLElement | null>;
  /** More choices, between the format and the preview. */
  children?: ReactNode;
}

/** Format, preview and what became of the print; for one document and for many. */
export function PrintDialog({
  title,
  description,
  entity,
  documentId,
  choices,
  print,
  submitLabel,
  onPrint,
  onClose,
  opener,
  children,
}: PrintDialogProps): JSX.Element {
  const { t } = useI18n();
  const { formats, chosen, choose } = choices;
  const { phase, message } = print;
  const working = phase === "working";
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent
        className="max-h-[calc(100dvh-2rem)] max-w-3xl overflow-y-auto"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          opener.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <div className="flex min-w-0 flex-col gap-4">
          {formats.length > 1 ? (
            <SelectWidget
              def={{
                name: "print_format",
                type: "select",
                label: t("printing.jobs.format"),
                options: {
                  choices: formats.map((item) => ({ value: item.id, label: item.title })),
                },
              }}
              value={chosen?.id}
              disabled={working}
              onChange={(value) => {
                if (typeof value !== "string") return;
                choose(value);
                print.forget();
              }}
            />
          ) : null}
          {children}
          {chosen === undefined ? null : (
            <DocumentPreview formatId={chosen.id} entity={entity} documentId={documentId} />
          )}
        </div>
        <DialogFooter className="items-center gap-2 sm:justify-between">
          <p
            role={phase === "failed" ? "alert" : "status"}
            className={
              phase === "failed" ? "text-sm text-destructive" : "text-sm text-muted-foreground"
            }
          >
            {message}
          </p>
          <div className="flex shrink-0 flex-wrap justify-end gap-2">
            {phase === "waiting" ? (
              <Button type="button" variant="outline" onClick={() => void print.checkAgain()}>
                <RefreshCw aria-hidden="true" />
                {t("printing.jobs.check_again")}
              </Button>
            ) : null}
            {/* Not `disabled`: that drops the focus the moment the button is pressed. */}
            <Button
              type="button"
              aria-disabled={working}
              onClick={working ? undefined : onPrint}
              className="aria-disabled:opacity-50"
            >
              <Printer aria-hidden="true" />
              {phase === "failed" ? t("printing.jobs.retry") : submitLabel}
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
