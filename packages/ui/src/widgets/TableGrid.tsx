import { type FieldDef, fieldLabel, needsValue } from "@justerp/engine";
import { Plus } from "lucide-react";
import {
  type DragEvent,
  type FocusEvent,
  type JSX,
  type KeyboardEvent,
  type RefObject,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { cn } from "../cn.js";
import { Button } from "../components/ui/button.js";
import { Table, TableBody, TableHead, TableHeader, TableRow } from "../components/ui/table.js";
import { useUiText } from "../text.js";
import { type RowCommand, arrowsLeaveControl, opensMenu, rowCommand } from "./grid-keys.js";
import { usePendingLinks } from "./PendingLinksScope.js";
import type { GridColumn } from "./table-columns.js";
import type { RowErrors } from "./TableCards.js";
import { ColumnTitle } from "./TableColumnTitle.js";
import { type CellContext, isNarrowColumn, isNumberColumn } from "./TableGridCell.js";
import { type GridView, TableGridRow } from "./TableGridRow.js";
import type { ChildRow, TableRows } from "./useTableRows.js";

export interface TableGridProps extends CellContext {
  def: FieldDef;
  controlId: string;
  describedBy: string | undefined;
  rows: ChildRow[];
  table: TableRows;
  /** Every column of a row; the sheet shows them all. */
  columns: FieldDef[];
  /** The columns in the grid. */
  shown: GridColumn[];
  locked: boolean;
  /** The form is being saved: controls stay where they are but take no input. */
  busy: boolean;
  /** Validation messages by row and column. */
  rowErrors?: RowErrors;
  addButton: RefObject<HTMLButtonElement | null>;
  /** A row is about to open; `from` had the focus. */
  onOpenRow: (from: Element | null) => void;
}

interface CellPlace {
  row: string;
  column: string;
}

const CONTROL = "input, button, [role=checkbox]";

/** The browser leaves a half-hidden control where it is; the scroller's padding says what hides it. */
function bringIntoView(control: Element): void {
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom has none
  control.scrollIntoView?.({ block: "nearest", inline: "nearest" });
}

/**
 * Child rows on a wide screen, filled in like a spreadsheet. Every cell holds
 * its editor, so nothing has to be "opened" first: Tab goes to the next cell,
 * Enter one row down (from the last row into a new one), Escape gives the cell
 * the value back it had when it was entered. `grid-keys` has the shortcuts of
 * the row commands.
 */
export function TableGrid(props: TableGridProps): JSX.Element {
  const { def, controlId, rows, table, columns, shown, locked, addButton } = props;
  const { locale, currency, columnExtras } = props;
  const { t } = useUiText();
  const { actions, startedKey } = table;
  const links = usePendingLinks();
  const element = useRef<HTMLTableElement>(null);
  /** The cell being edited, with the value to go back to. */
  const entered = useRef<(CellPlace & { value: unknown }) | null>(null);
  /** What had the focus last, in the grid or in a list one of its cells opened. */
  const lastFocused = useRef<EventTarget | null>(null);
  /** Where the focus goes once the row is on the page. */
  const pendingFocus = useRef<CellPlace | "add" | null>(null);
  const [drag, setDrag] = useState<{ from: number; to: number } | null>(null);
  const [menuKey, setMenuKey] = useState<string | null>(null);
  const helpId = `${controlId}-keys`;

  // Saving ends the visit: Escape must not bring back what was there before.
  const { busy } = props;
  useEffect(() => {
    if (busy) entered.current = null;
  }, [busy]);

  // An editable table never starts out bare: there is a row to type into.
  const visibleKeys = [...table.keys, ...(startedKey === null ? [] : [startedKey])];
  const needsRow = !locked && visibleKeys.length === 0;
  useEffect(() => {
    if (needsRow) actions.startRow();
  }, [needsRow, actions]);

  const rowElement = (key: string): HTMLElement | null =>
    element.current?.querySelector(`[data-row="${CSS.escape(key)}"]`) ?? null;

  /** Focuses a cell; a read-only one passes the focus on to the first control of its row. */
  function focusCell({ row, column }: CellPlace): boolean {
    const line = rowElement(row);
    const cell = line?.querySelector(`[data-cell="${CSS.escape(column)}"]`);
    const control =
      cell?.querySelector<HTMLElement>(CONTROL) ??
      line?.querySelector<HTMLElement>(`[data-cell] :is(${CONTROL})`);
    if (control === null || control === undefined) return false;
    control.focus();
    bringIntoView(control);
    if (control instanceof HTMLInputElement && control.type === "text") control.select();
    return true;
  }

  useEffect(() => {
    const target = pendingFocus.current;
    if (target === null) return;
    if (target === "add") addButton.current?.focus();
    else if (!focusCell(target)) return;
    pendingFocus.current = null;
  });

  const firstColumn = shown[0]?.def.name ?? "";
  function startRow(): void {
    pendingFocus.current = { row: actions.startRow(), column: firstColumn };
    // Already on the page when a row was started before.
    if (focusCell(pendingFocus.current)) pendingFocus.current = null;
  }

  function run(command: RowCommand, key: string): void {
    const column = entered.current?.column ?? firstColumn;
    if (command === "open") {
      const cell = rowElement(key)?.querySelector(`[data-cell="${CSS.escape(column)}"]`);
      props.onOpenRow(cell?.querySelector(CONTROL) ?? document.activeElement);
      actions.openRow(key);
      return;
    }
    if (command === "up" || command === "down") {
      const moved = actions.moveRow(key, command === "up" ? -1 : 1);
      if (moved) pendingFocus.current = { row: key, column };
      return;
    }
    if (command === "duplicate") {
      const copy = actions.duplicateRow(key);
      if (copy !== null) pendingFocus.current = { row: copy, column };
      return;
    }
    const at = visibleKeys.indexOf(key);
    const neighbour = visibleKeys[at + 1] ?? visibleKeys[at - 1];
    pendingFocus.current = neighbour === undefined ? "add" : { row: neighbour, column };
    if (key === startedKey) actions.dropStartedRow();
    else actions.removeRow(key);
  }

  // Rows are memoised and must not render because the table did: they get
  // functions that never change and call the newest ones.
  const newest = useRef({ run, focusCell });
  useEffect(() => {
    newest.current = { run, focusCell };
  });
  const view = useMemo<GridView>(
    () => ({
      gridId: controlId,
      table: def.name,
      columns: shown,
      labels: Object.fromEntries(columns.map((column) => [column.name, fieldLabel(column)])),
      locked,
      actions,
      locale,
      currency,
      columnExtras,
      run: (command, key) => newest.current.run(command, key),
      onMenu: (key, open) => setMenuKey(open ? key : null),
      onMenuClosed: (key) => {
        // A command has its own idea; without one, back to the cell.
        if (pendingFocus.current !== null) return;
        const active = document.activeElement;
        if (active !== null && active !== document.body) return;
        newest.current.focusCell({ row: key, column: entered.current?.column ?? "" });
      },
    }),
    [controlId, def.name, shown, columns, locked, actions, locale, currency, columnExtras],
  );

  /** The cell an event comes from; events of open menus and lists bubble here too, but are not ours. */
  function placeOf(event: { currentTarget: Element; target: EventTarget }): CellPlace | null {
    if (!(event.target instanceof Element) || !event.currentTarget.contains(event.target)) {
      return null;
    }
    const row = event.target.closest<HTMLElement>("[data-row]")?.dataset.row;
    const column = event.target.closest<HTMLElement>("[data-cell]")?.dataset.cell;
    return row === undefined || column === undefined ? null : { row, column };
  }

  const valueAt = ({ row, column }: CellPlace): unknown => actions.readCell(row, column) ?? null;

  function onFocus(event: FocusEvent<HTMLTableElement>): void {
    // Back from the cell's own search or list is still the same visit.
    const stayed = event.relatedTarget === null || event.relatedTarget === lastFocused.current;
    lastFocused.current = event.target;
    const place = placeOf(event);
    if (place === null) return;
    const before = entered.current;
    if (stayed && before?.row === place.row && before.column === place.column) return;
    entered.current = { ...place, value: valueAt(place) };
  }

  /** One row up or down in the same column; down from the last row into a new one. */
  function goToRow({ row, column }: CellPlace, delta: 1 | -1, mayStart: boolean): void {
    const next = visibleKeys[visibleKeys.indexOf(row) + delta];
    if (next !== undefined) focusCell({ row: next, column });
    else if (delta === 1 && mayStart && row !== startedKey) startRow();
  }

  function undoCell(place: CellPlace): boolean {
    const typed = { field: place.column, row: { table: def.name, key: place.row } };
    if (links.get(typed) !== null) {
      links.cancel(typed);
      // Written again, so that a row with nothing else in it is empty again.
      actions.typeCell(place.row, place.column, valueAt(place));
      return true;
    }
    const before = entered.current;
    if (before?.row !== place.row || before.column !== place.column) return false;
    if (valueAt(place) !== before.value) {
      actions.typeCell(place.row, place.column, before.value);
      return true;
    }
    if (place.row !== startedKey || table.keys.length === 0) return false;
    pendingFocus.current = { row: table.keys.at(-1) ?? "", column: place.column };
    actions.dropStartedRow();
    return true;
  }

  /** `true` when the key was one of the grid's. */
  function handleKey(event: KeyboardEvent<HTMLTableElement>, place: CellPlace): boolean {
    const command = rowCommand(event);
    if (command !== null) {
      run(command, place.row);
      return true;
    }
    if (event.altKey || event.ctrlKey || event.metaKey) return false;
    const control = event.target as HTMLElement;
    if (opensMenu(event)) {
      setMenuKey(place.row);
      return true;
    }
    switch (event.key) {
      case "Enter":
        if (!event.shiftKey && control.closest('[data-enter="open"]') !== null) return false;
        goToRow(place, event.shiftKey ? -1 : 1, true);
        return true;
      case "ArrowUp":
      case "ArrowDown":
        if (event.shiftKey || !arrowsLeaveControl(control)) return false;
        goToRow(place, event.key === "ArrowUp" ? -1 : 1, false);
        return true;
      case "Escape":
        return undoCell(place);
      default:
        return false;
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTableElement>): void {
    if (locked || event.nativeEvent.isComposing) return;
    const place = placeOf(event);
    if (place === null || !handleKey(event, place)) return;
    event.preventDefault();
    event.stopPropagation();
  }

  function onDragOver(event: DragEvent<HTMLTableElement>): void {
    if (drag === null || !(event.target instanceof Element)) return;
    const key = event.target.closest<HTMLElement>("[data-row]")?.dataset.row;
    const to = key === undefined ? -1 : table.keys.indexOf(key);
    if (to === -1) return;
    event.preventDefault();
    if (to !== drag.to) setDrag({ ...drag, to });
  }

  function dropAt(index: number): "before" | "after" | null {
    if (drag?.to !== index || drag.to === drag.from) return null;
    return drag.to < drag.from ? "before" : "after";
  }

  return (
    <fieldset disabled={busy} className="flex min-w-0 flex-col gap-2">
      {/* The scroller keeps a focused cell clear of the column of row actions, which stays. */}
      <div className="w-full overflow-hidden rounded-md border border-input [&>div]:scroll-pe-12">
        <Table
          ref={element}
          id={controlId}
          role={locked ? undefined : "grid"}
          aria-label={fieldLabel(def)}
          aria-describedby={cn(!locked && helpId, props.describedBy) || undefined}
          onFocus={onFocus}
          // After Tab, not on focus: a click must not move what is under the pointer.
          onKeyUp={(event) => {
            if (event.key === "Tab") bringIntoView(event.target as Element);
          }}
          // Before the controls: Enter on a button would press it.
          onKeyDownCapture={onKeyDown}
          onDragStart={(event) => {
            const handle = (event.target as HTMLElement).closest("[data-drag-handle]");
            const key = handle?.closest<HTMLElement>("[data-row]")?.dataset.row;
            if (key === undefined) return;
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("text/plain", key);
            const from = table.keys.indexOf(key);
            setDrag({ from, to: from });
          }}
          onDragOver={onDragOver}
          onDrop={(event) => {
            if (drag === null) return;
            event.preventDefault();
            actions.moveRow(table.keys[drag.from] ?? "", drag.to - drag.from);
            setDrag(null);
          }}
          onDragEnd={() => setDrag(null)}
        >
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead scope="col" className="w-px border-e border-border px-1">
                <span className="sr-only">{t("ui.table.row_number")}</span>
              </TableHead>
              {shown.map(({ def: column }) => (
                <TableHead
                  key={column.name}
                  scope="col"
                  className={cn(
                    "border-e border-border px-1.5 text-xs xl:px-2 xl:text-sm",
                    isNumberColumn(column) && "text-end",
                    // Still grows with its content; what is left goes to names and texts.
                    isNarrowColumn(column) && "w-20 xl:w-24",
                  )}
                >
                  <ColumnTitle column={column} gridId={controlId} />
                  {needsValue(column) && !locked ? (
                    <span aria-hidden="true">{"\u00a0*"}</span>
                  ) : null}
                </TableHead>
              ))}
              <TableHead scope="col" className="sticky end-0 w-px bg-card p-0">
                <span className="sr-only">{t("ui.table.actions")}</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {visibleKeys.map((key, index) => (
              <TableGridRow
                key={key}
                view={view}
                rowKey={key}
                row={rows[index] ?? table.blank}
                index={index}
                last={index === rows.length - 1}
                started={key === startedKey}
                menuOpen={key === menuKey}
                errors={props.rowErrors?.[index]}
                drop={dropAt(index)}
              />
            ))}
          </TableBody>
        </Table>
      </div>
      {rows.length === 0 && locked ? (
        <p className="text-sm text-muted-foreground">{t("ui.table.empty")}</p>
      ) : null}
      {locked ? null : (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <Button
            type="button"
            variant="outline"
            size="sm"
            ref={addButton}
            onClick={startRow}
            // In large text the label takes two lines instead of widening the page.
            className="h-auto min-h-8 max-w-full whitespace-normal"
          >
            <Plus className="size-4" aria-hidden="true" />
            {t("ui.table.add")}
          </Button>
          <p id={helpId} className="text-xs text-muted-foreground">
            {t("ui.table.keys")}
          </p>
        </div>
      )}
    </fieldset>
  );
}
