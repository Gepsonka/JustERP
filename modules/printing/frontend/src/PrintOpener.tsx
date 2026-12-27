import { useI18n } from "@justerp/engine";
import { Button, type ButtonProps } from "@justerp/ui";
import { Printer } from "lucide-react";
import type { JSX, Ref } from "react";
import type { Print } from "./usePrint.js";

const LABELS = {
  idle: "printing.jobs.print",
  working: "printing.jobs.working",
  waiting: "printing.jobs.waiting",
  failed: "printing.jobs.failed",
} as const;

export interface PrintOpenerProps extends Pick<ButtonProps, "variant" | "size" | "onClick"> {
  ref: Ref<HTMLButtonElement>;
  print: Pick<Print<never>, "phase" | "message">;
  open: boolean;
}

/** Opens the print dialog. A print goes on without it, so the button says how it stands. */
export function PrintOpener({ print, open, ref, ...button }: PrintOpenerProps): JSX.Element {
  const { t } = useI18n();
  return (
    <>
      <Button ref={ref} type="button" aria-haspopup="dialog" {...button}>
        <Printer aria-hidden="true" />
        {t(LABELS[print.phase])}
      </Button>
      {/* The open dialog says it itself. */}
      <span role="status" className="sr-only">
        {open ? null : print.message}
      </span>
    </>
  );
}
