import { type FieldDef, fieldLabel } from "@justerp/engine";
import { ArrowDown, ArrowUp, CircleAlert, MoreHorizontal, Trash2 } from "lucide-react";
import type { JSX } from "react";
import { cn } from "../cn.js";
import { Button } from "../components/ui/button.js";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu.js";
import { useUiText } from "../text.js";
import { formatFieldValue } from "./field-display.js";
import { type LinkWidgetExtra, useLinkLabel } from "./LinkWidget.js";
import { cardColumns, visibleDetails } from "./table-columns.js";
import type { ChildRow, RowViewProps } from "./TableCards.js";

export interface TableRowCardProps extends RowViewProps {
  row: ChildRow;
  index: number;
  /** Number of rows in the table. */
  count: number;
  /** Id of the button that opens the row. */
  buttonId: string;
  /** Validation messages of this row. */
  problems: string[];
  onOpen: () => void;
  onMove: (to: number) => void;
  onRemove: () => void;
  /** The card went away while its menu was closing: the focus needs a new place. */
  onGone: (event: Event) => void;
}

/** One child row as a card: tap to open it, a menu to move or remove it. */
export function TableRowCard({
  row,
  index,
  count,
  buttonId,
  problems,
  columns,
  locked,
  locale,
  currency,
  columnExtras,
  onOpen,
  onMove,
  onRemove,
  onGone,
}: TableRowCardProps): JSX.Element {
  const { t } = useUiText();
  return (
    <li
      className={cn(
        "flex items-stretch rounded-md border bg-background",
        problems.length > 0 ? "border-destructive" : "border-input",
      )}
    >
      <button
        type="button"
        id={buttonId}
        data-invalid={problems.length > 0 ? "" : undefined}
        onClick={onOpen}
        className="min-h-[44px] min-w-0 flex-1 rounded-md p-3 text-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="sr-only">
          {t(locked ? "ui.table.view_row" : "ui.table.edit_row", { row: index + 1 })}
        </span>
        <RowSummary
          row={row}
          columns={columns}
          locale={locale}
          currency={currency}
          columnExtras={columnExtras}
        />
        {problems.map((problem) => (
          <span key={problem} className="mt-1 flex items-center gap-1 text-sm text-destructive">
            <CircleAlert className="size-4 shrink-0" aria-hidden="true" />
            {problem}
          </span>
        ))}
      </button>
      {locked ? null : (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label={t("ui.table.row_actions", { row: index + 1 })}
              className="shrink-0"
            >
              <MoreHorizontal className="size-4" aria-hidden="true" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            align="end"
            onCloseAutoFocus={(event) => {
              // The menu's own button gets the focus back unless its row was removed.
              if (document.getElementById(buttonId) === null) onGone(event);
            }}
          >
            <DropdownMenuItem disabled={index === 0} onSelect={() => onMove(index - 1)}>
              <ArrowUp aria-hidden="true" />
              {t("ui.table.move_up")}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={index === count - 1} onSelect={() => onMove(index + 1)}>
              <ArrowDown aria-hidden="true" />
              {t("ui.table.move_down")}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={onRemove}>
              <Trash2 aria-hidden="true" />
              {t("ui.table.remove")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </li>
  );
}

function RowSummary({
  columns,
  row,
  locale,
  currency,
  columnExtras,
}: Pick<RowViewProps, "columns" | "locale" | "currency" | "columnExtras"> & {
  row: ChildRow;
}): JSX.Element {
  const { t } = useUiText();
  const { title, details } = cardColumns(columns);
  const display = {
    yes: t("ui.value.yes"),
    no: t("ui.value.no"),
    ...(locale === undefined ? {} : { locale }),
    ...(currency === undefined ? {} : { currency }),
  };
  const show = (column: FieldDef): JSX.Element | string =>
    column.type === "link" && typeof row[column.name] === "string" ? (
      <LinkText id={row[column.name] as string} loadLabel={columnExtras?.(column).loadLabel} />
    ) : (
      formatFieldValue(column, row[column.name], display)
    );
  const heading = title === undefined ? "" : show(title);
  return (
    <>
      <span className="block truncate text-sm font-medium">
        {heading === "" ? t("ui.table.untitled") : heading}
      </span>
      <span className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-sm">
        {visibleDetails(details, row).map((column) => (
          <span key={column.name} className="min-w-0 max-w-full truncate tabular-nums">
            <span className="text-muted-foreground">{fieldLabel(column)}</span> {show(column)}
          </span>
        ))}
      </span>
    </>
  );
}

function LinkText({
  id,
  loadLabel,
}: {
  id: string;
  loadLabel: LinkWidgetExtra["loadLabel"];
}): JSX.Element {
  return <>{useLinkLabel(id, loadLabel)}</>;
}
