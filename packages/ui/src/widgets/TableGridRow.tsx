import { type FieldDef, fieldLabel } from "@justerp/engine";
import {
  ArrowDown,
  ArrowUp,
  CircleAlert,
  Copy,
  GripVertical,
  MoreHorizontal,
  PanelRight,
  Trash2,
} from "lucide-react";
import { type JSX, memo } from "react";
import { cn } from "../cn.js";
import { Button } from "../components/ui/button.js";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu.js";
import { TableCell, TableRow } from "../components/ui/table.js";
import { useUiText } from "../text.js";
import { helpText } from "./field.js";
import { type RowCommand, SHORTCUTS } from "./grid-keys.js";
import { LinkRow } from "./PendingLinksScope.js";
import type { GridColumn } from "./table-columns.js";
import { columnHelpId } from "./TableColumnTitle.js";
import {
  type CellContext,
  GridCellEditor,
  GridCellText,
  enterOpens,
  isNarrowColumn,
  isNumberColumn,
} from "./TableGridCell.js";
import type { ChildRow, RowActions } from "./useTableRows.js";

/** The same for every row, and the same object until the table itself changes. */
export interface GridView extends CellContext {
  gridId: string;
  /** Name of the table field. */
  table: string;
  columns: GridColumn[];
  /** Labels of all columns, for problems in columns the grid does not show. */
  labels: Record<string, string>;
  locked: boolean;
  actions: RowActions;
  run: (command: RowCommand, key: string) => void;
  onMenu: (key: string, open: boolean) => void;
  /** The menu is gone and the focus needs a place. */
  onMenuClosed: (key: string) => void;
}

export interface TableGridRowProps {
  view: GridView;
  rowKey: string;
  row: ChildRow;
  index: number;
  last: boolean;
  /** The empty row that is not part of the document yet. */
  started: boolean;
  menuOpen: boolean;
  /** Validation messages by column. */
  errors: Record<string, string> | undefined;
  /** Where a dragged row would land: above or below this one. */
  drop: "before" | "after" | null;
}

function sameEntries(
  left: Record<string, unknown> = {},
  right: Record<string, unknown> = {},
): boolean {
  const names = Object.keys(right);
  return (
    names.length === Object.keys(left).length &&
    names.every((name) => Object.is(left[name], right[name]))
  );
}

/**
 * One row of the grid. Memoised by what is in it (the form hands out new
 * copies of every row at each edit): typing changes one row, and with two
 * hundred of them rendering the others would make every keystroke wait.
 */
export const TableGridRow = memo(TableGridRowInner, (before, after) => {
  const { errors: errorsBefore, row: rowBefore, ...propsBefore } = before;
  const { errors: errorsAfter, row: rowAfter, ...propsAfter } = after;
  return (
    sameEntries(errorsBefore, errorsAfter) &&
    sameEntries(rowBefore, rowAfter) &&
    sameEntries(propsBefore, propsAfter)
  );
});

function TableGridRowInner({
  view,
  rowKey,
  row,
  index,
  last,
  started,
  menuOpen,
  errors = {},
  drop,
}: TableGridRowProps): JSX.Element {
  const { t } = useUiText();
  const { columns, locked, actions, gridId } = view;
  const problems = Object.entries(errors);
  const messageId = (column: string): string => `${gridId}-${rowKey}-${column}-problem`;
  // As under a form's field: the help text first, then what is wrong.
  const describedBy = (column: FieldDef, fine: boolean): string | undefined =>
    [
      helpText(column) === undefined ? null : columnHelpId(gridId, column.name),
      fine ? null : messageId(column.name),
    ]
      .filter((id) => id !== null)
      .join(" ") || undefined;
  return (
    <LinkRow table={view.table} rowKey={rowKey}>
      <TableRow
        data-row={rowKey}
        className={cn(
          "hover:bg-transparent",
          problems.length > 0 && "border-b-0",
          drop === "before" && "border-t-2 border-t-primary",
          drop === "after" && "border-b-2 border-b-primary",
        )}
      >
        <th
          scope="row"
          draggable={!locked && !started}
          data-drag-handle={locked || started ? undefined : ""}
          title={locked || started ? undefined : t("ui.table.drag")}
          className={cn(
            "group w-px border-e border-border px-1 text-center text-xs font-normal text-muted-foreground tabular-nums",
            !locked && !started && "cursor-grab active:cursor-grabbing",
          )}
        >
          <span className="flex min-w-6 items-center justify-center">
            {locked || started ? (
              index + 1
            ) : (
              <>
                <span className="group-hover:hidden">{index + 1}</span>
                <GripVertical className="hidden size-4 group-hover:block" aria-hidden="true" />
              </>
            )}
          </span>
        </th>
        {columns.map(({ def, width }) => {
          const value = row[def.name];
          const readOnly = locked || isComputed(def);
          const problem = errors[def.name];
          return (
            <TableCell
              key={def.name}
              data-cell={def.name}
              data-enter={!readOnly && enterOpens(def, value, started) ? "open" : undefined}
              aria-readonly={!locked && readOnly ? true : undefined}
              className={cn(
                "h-9 border-e border-border p-0",
                isNumberColumn(def) && "text-end tabular-nums",
                // The server fills it in: shaded, so that nobody tries to type there.
                !locked && readOnly && "bg-muted",
              )}
            >
              <CellBox narrow={isNarrowColumn(def)} width={width}>
                {readOnly ? (
                  <span className="block truncate px-1.5 py-2 xl:px-2">
                    <GridCellText
                      column={def}
                      value={value}
                      locale={view.locale}
                      currency={view.currency}
                      columnExtras={view.columnExtras}
                    />
                  </span>
                ) : (
                  <GridCellEditor
                    column={def}
                    value={value}
                    label={t("ui.table.cell", { column: fieldLabel(def), row: index + 1 })}
                    invalid={problem !== undefined}
                    describedBy={describedBy(def, problem === undefined)}
                    locale={view.locale}
                    currency={view.currency}
                    columnExtras={view.columnExtras}
                    onChange={(cell) => actions.typeCell(rowKey, def.name, cell)}
                    onOpenRow={() => view.run("open", rowKey)}
                  />
                )}
              </CellBox>
            </TableCell>
          );
        })}
        <TableCell className="sticky end-0 w-px bg-card p-0">
          <RowMenu
            index={index}
            last={last}
            started={started}
            locked={locked}
            onRun={(command) => view.run(command, rowKey)}
            open={menuOpen}
            onOpenChange={(open) => view.onMenu(rowKey, open)}
            onClosed={() => view.onMenuClosed(rowKey)}
          />
        </TableCell>
      </TableRow>
      {problems.length === 0 ? null : (
        <TableRow className="hover:bg-transparent">
          <TableCell className="border-e border-border p-0" />
          <TableCell colSpan={columns.length + 1} className="px-2 pb-2 pt-1">
            {problems.map(([column, message]) => {
              const text = (
                <p
                  key={column}
                  id={messageId(column)}
                  role="alert"
                  className="flex items-center gap-1 text-sm text-destructive"
                >
                  <CircleAlert className="size-4 shrink-0" aria-hidden="true" />
                  {problemText(t, index + 1, view.labels[column] ?? column, message)}
                </p>
              );
              if (columns.some(({ def }) => def.name === column && !isComputed(def))) return text;
              // No cell to correct it in: the way there is the row's sheet. A
              // failed save finds this place by the attribute.
              return (
                <div
                  key={column}
                  data-form-problem=""
                  className="flex flex-wrap items-center gap-2"
                >
                  {text}
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => view.run("open", rowKey)}
                  >
                    {t("ui.table.open_row_number", { row: index + 1 })}
                  </Button>
                </div>
              );
            })}
          </TableCell>
        </TableRow>
      )}
    </LinkRow>
  );
}

/** The server fills it in. */
function isComputed(column: FieldDef): boolean {
  return column.read_only === true || column.type === "computed";
}

/** "Row 2, Rate: …", without naming the column twice when the message does. */
function problemText(
  t: (key: string, args?: Record<string, unknown>) => string,
  row: number,
  column: string,
  message: string,
): string {
  return message.toLocaleLowerCase().includes(column.toLocaleLowerCase())
    ? t("ui.table.row_problem", { row, message })
    : t("ui.table.cell_problem", { row, column, message });
}

/**
 * The width of a cell. Narrow columns grow with their content; in the others
 * the content must not decide, or one long name would push the amounts away.
 */
function CellBox({
  narrow,
  width,
  children,
}: {
  narrow: boolean;
  width: number | undefined;
  children: JSX.Element;
}): JSX.Element {
  const style = width === undefined ? undefined : { minWidth: `${width / 16}rem` };
  if (narrow) return <div style={style}>{children}</div>;
  return (
    <div style={style} className={width === undefined ? "min-w-24 xl:min-w-32" : undefined}>
      <div className="w-0 min-w-full">{children}</div>
    </div>
  );
}

interface RowMenuProps {
  index: number;
  last: boolean;
  started: boolean;
  locked: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRun: (command: RowCommand) => void;
  onClosed: () => void;
}

/** Not in the Tab order: Shift+F10 opens it, and its commands have shortcuts. */
function RowMenu({
  index,
  last,
  started,
  locked,
  open,
  onOpenChange,
  onRun,
  onClosed,
}: RowMenuProps): JSX.Element {
  const { t } = useUiText();
  if (locked) {
    return (
      <Button
        type="button"
        variant="ghost"
        size="icon"
        aria-label={t("ui.table.open_row_number", { row: index + 1 })}
        onClick={() => onRun("open")}
      >
        <PanelRight className="size-4" aria-hidden="true" />
      </Button>
    );
  }
  const items: { command: RowCommand; icon: typeof Copy; label: string; disabled?: boolean }[] = [
    { command: "open", icon: PanelRight, label: t("ui.table.open_row") },
    { command: "duplicate", icon: Copy, label: t("ui.table.duplicate"), disabled: started },
    {
      command: "up",
      icon: ArrowUp,
      label: t("ui.table.move_up"),
      disabled: started || index === 0,
    },
    { command: "down", icon: ArrowDown, label: t("ui.table.move_down"), disabled: started || last },
    { command: "remove", icon: Trash2, label: t("ui.table.remove") },
  ];
  return (
    <DropdownMenu modal={false} open={open} onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          tabIndex={-1}
          aria-label={t("ui.table.row_actions", { row: index + 1 })}
        >
          <MoreHorizontal className="size-4" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        // The grid knows better where the focus belongs: in the cell the
        // person came from, or in the row that moved or was added.
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          onClosed();
        }}
      >
        {items.map(({ command, icon: Icon, label, disabled }) => (
          <DropdownMenuItem key={command} disabled={disabled} onSelect={() => onRun(command)}>
            <Icon aria-hidden="true" />
            {label}
            <DropdownMenuShortcut className="ps-4 tracking-normal">
              {SHORTCUTS[command]}
            </DropdownMenuShortcut>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
