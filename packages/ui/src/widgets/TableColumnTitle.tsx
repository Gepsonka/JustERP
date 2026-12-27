import { type FieldDef, fieldLabel } from "@justerp/engine";
import type { JSX } from "react";
import { cn } from "../cn.js";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover.js";
import { HELP_CLASSES, helpText } from "./field.js";

/** Id of a grid column's help text, for the cells below it. */
export function columnHelpId(gridId: string, column: string): string {
  return `${gridId}-${column}-help`;
}

/**
 * A column's heading in the grid. A help text would widen the column, so the
 * heading is a button that shows it on a click or a tap.
 */
export function ColumnTitle({ column, gridId }: { column: FieldDef; gridId: string }): JSX.Element {
  const label = fieldLabel(column);
  const help = helpText(column);
  if (help === undefined) return <>{label}</>;
  const helpId = columnHelpId(gridId, column.name);
  return (
    <>
      {/* Hidden, and still read out wherever it is named as a description. */}
      <span id={helpId} hidden>
        {help}
      </span>
      <Popover>
        <PopoverTrigger asChild>
          <button
            type="button"
            aria-describedby={helpId}
            className="rounded-sm underline decoration-dotted underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {label}
          </button>
        </PopoverTrigger>
        <PopoverContent
          aria-label={label}
          collisionPadding={8}
          className={cn("w-auto max-w-[min(18rem,90vw)] p-3 text-sm", HELP_CLASSES)}
        >
          {help}
        </PopoverContent>
      </Popover>
    </>
  );
}
