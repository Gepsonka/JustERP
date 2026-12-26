import { useI18n } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { Printer, RefreshCw } from "lucide-react";
import type { JSX } from "react";
import type { Print } from "./usePrint.js";

interface PrintControlsProps {
  /** Accessible name of the button. */
  name: string;
  label: string;
  disabled: boolean;
  state: Pick<Print<never>, "phase" | "message" | "checkAgain">;
  onPrint: () => void;
}

/** The print button with its messages, the same for one document and for many. */
export function PrintControls({
  name,
  label,
  disabled,
  state,
  onPrint,
}: PrintControlsProps): JSX.Element {
  const { t } = useI18n();
  const { phase, message, checkAgain } = state;
  return (
    <span className="inline-flex flex-col gap-1">
      <span className="inline-flex gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled || phase === "working"}
          onClick={onPrint}
          aria-label={name}
        >
          <Printer size={16} aria-hidden />
          {label}
        </Button>
        {phase === "waiting" ? (
          <Button type="button" variant="outline" size="sm" onClick={() => void checkAgain()}>
            <RefreshCw size={16} aria-hidden />
            {t("printing.jobs.check_again")}
          </Button>
        ) : null}
      </span>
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
