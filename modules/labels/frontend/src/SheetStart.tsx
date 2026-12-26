/**
 * The first free label of a partly used sheet: type its number or click on
 * it. A sheet has up to several hundred labels, too small for a finger, so
 * on phones the drawing only shows where the number is.
 */
import { useI18n } from "@justerp/engine";
import { IntWidget, useIsCompact } from "@justerp/ui";
import type { JSX } from "react";

export interface SheetStartProps {
  columns: number;
  rows: number;
  /** 1 is the top left label; counted row by row. */
  start: number;
  onChange: (start: number) => void;
}

export function SheetStart({ columns, rows, start, onChange }: SheetStartProps): JSX.Element {
  const { t, language } = useI18n();
  const compact = useIsCompact();
  const count = columns * rows;
  const positions = Array.from({ length: count }, (_, index) => index + 1);
  const look = (position: number): string =>
    `h-3.5 rounded-[2px] border ${
      position < start
        ? "border-border bg-muted"
        : position === start
          ? "border-primary bg-primary"
          : "border-primary bg-primary-soft"
    }`;
  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="sr-only">{t("labels.print.start")}</legend>
      <div className="w-40">
        <IntWidget
          def={{ name: "start", type: "int", label: t("labels.print.start") }}
          value={start}
          locale={language}
          onChange={(value) => {
            // While the box is empty the last number counts.
            if (typeof value === "number") onChange(Math.min(Math.max(value, 1), count));
          }}
        />
      </div>
      <div
        className="grid w-40 gap-0.5 rounded-md border border-border p-1"
        style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
      >
        {positions.map((position) =>
          compact ? (
            <span key={position} className={look(position)} />
          ) : (
            <button
              key={position}
              type="button"
              aria-pressed={position === start}
              aria-label={t("labels.print.start_at", { position })}
              onClick={() => onChange(position)}
              className={`${look(position)} focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring`}
            />
          ),
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        {t(compact ? "labels.print.start_help_phone" : "labels.print.start_help")}
      </p>
    </fieldset>
  );
}
