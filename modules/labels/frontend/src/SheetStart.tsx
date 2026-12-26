/** Pick the first free label of a partly used sheet by clicking on it. */
import { useI18n } from "@justerp/engine";
import type { JSX } from "react";

export interface SheetStartProps {
  columns: number;
  rows: number;
  /** 1 is the top left label; counted row by row. */
  start: number;
  onChange: (start: number) => void;
}

export function SheetStart({ columns, rows, start, onChange }: SheetStartProps): JSX.Element {
  const { t } = useI18n();
  const positions = Array.from({ length: columns * rows }, (_, index) => index + 1);
  return (
    <fieldset className="flex flex-col gap-1">
      <legend className="mb-1 text-[13px] font-medium text-muted-foreground">
        {t("labels.print.start")}
      </legend>
      <div
        className="grid w-40 gap-0.5 rounded-md border border-border p-1"
        style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
      >
        {positions.map((position) => (
          <button
            key={position}
            type="button"
            aria-pressed={position === start}
            aria-label={t("labels.print.start_at", { position })}
            onClick={() => onChange(position)}
            className={`h-3.5 rounded-[2px] border text-[8px] leading-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
              position < start
                ? "border-border bg-muted"
                : position === start
                  ? "border-primary bg-primary"
                  : "border-primary bg-primary-soft"
            }`}
          />
        ))}
      </div>
      <p className="text-sm text-muted-foreground">{t("labels.print.start_help")}</p>
    </fieldset>
  );
}
