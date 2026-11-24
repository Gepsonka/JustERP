import type { JSX, ReactNode } from "react";
import { useI18n } from "@justerp/engine";
import {
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@justerp/ui";

/** Comparison presets the statement endpoints accept. */
export type CompareMode = "" | "previous_period" | "previous_year";

/** One statement page's period selection state. */
export interface StatementControlValue {
  from: string;
  to: string;
  asOf: string;
  compare: CompareMode;
}

export interface StatementPeriodControlsProps {
  /** Range mode (trial balance, P&L) or a single balance-sheet as-of date. */
  mode: "range" | "as_of";
  value: StatementControlValue;
  onChange: (next: StatementControlValue) => void;
  /** Page actions (print, CSV) rendered beside the selectors. */
  children?: ReactNode;
}

/**
 * Period/as-of selector for every statement page: explicit dates plus the
 * comparison preset. Dates are the API's `YYYY-MM-DD`; blank inputs are
 * omitted from the request, so a partially typed date never 400s.
 */
export function StatementPeriodControls({
  mode,
  value,
  onChange,
  children,
}: StatementPeriodControlsProps): JSX.Element {
  const { t } = useI18n();
  return (
    <div className="mb-4 flex flex-wrap items-end gap-3 print:hidden">
      {mode === "range" ? (
        <>
          <div className="grid gap-1">
            <Label htmlFor="statement-from">{t("accounting.statements.from")}</Label>
            <Input
              id="statement-from"
              type="date"
              value={value.from}
              onChange={(event) => onChange({ ...value, from: event.target.value })}
            />
          </div>
          <div className="grid gap-1">
            <Label htmlFor="statement-to">{t("accounting.statements.to")}</Label>
            <Input
              id="statement-to"
              type="date"
              value={value.to}
              onChange={(event) => onChange({ ...value, to: event.target.value })}
            />
          </div>
        </>
      ) : (
        <div className="grid gap-1">
          <Label htmlFor="statement-as-of">{t("accounting.statements.as_of")}</Label>
          <Input
            id="statement-as-of"
            type="date"
            value={value.asOf}
            onChange={(event) => onChange({ ...value, asOf: event.target.value })}
          />
        </div>
      )}
      <div className="grid gap-1">
        <Label htmlFor="statement-compare">{t("accounting.statements.compare")}</Label>
        <Select
          value={value.compare === "" ? "none" : value.compare}
          onValueChange={(next) =>
            onChange({ ...value, compare: next === "none" ? "" : (next as CompareMode) })
          }
        >
          <SelectTrigger id="statement-compare" aria-label={t("accounting.statements.compare")}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="none">{t("accounting.statements.compare_none")}</SelectItem>
            <SelectItem value="previous_period">
              {t("accounting.statements.compare_previous_period")}
            </SelectItem>
            <SelectItem value="previous_year">
              {t("accounting.statements.compare_previous_year")}
            </SelectItem>
          </SelectContent>
        </Select>
      </div>
      {children !== undefined ? <div className="flex items-center gap-2">{children}</div> : null}
    </div>
  );
}
