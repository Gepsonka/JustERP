import { type FieldDef, type WidgetProps, fieldLabel, useWidget } from "@justerp/engine";
import { ArrowDown, ArrowUp, MoreHorizontal, Plus, Trash2 } from "lucide-react";
import { type ComponentType, type JSX, useEffect, useRef, useState } from "react";
import { ErrorBoundary } from "../components/error-boundary.js";
import { Button } from "../components/ui/button.js";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu.js";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "../components/ui/sheet.js";
import { useUiText } from "../text.js";
import { DataWidget } from "./DataWidget.js";
import { formatFieldValue } from "./field-display.js";
import { ShowFieldLabels } from "./field.js";
import { type LinkWidgetExtra, useLinkLabel } from "./LinkWidget.js";
import { cardColumns, isEmptyRow, moveItem, visibleDetails } from "./table-columns.js";

type Row = Record<string, unknown>;

/** Column types whose widget needs more of the document than one cell: edited as text. */
const TEXT_ONLY_TYPES = new Set(["dynamic_link", "attachment", "image"]);

export interface TableCardsProps {
  def: FieldDef;
  controlId: string;
  describedBy: string | undefined;
  columns: FieldDef[];
  rows: Row[];
  locked: boolean;
  locale?: string;
  /** Currency of the parent document. */
  currency?: string;
  /** Values of the parent document, offered to the column widgets. */
  formValues?: Record<string, unknown>;
  /** Callbacks a link column needs to search and to show titles. */
  columnExtras?: (column: FieldDef) => LinkWidgetExtra;
  onChange: (rows: Row[]) => void;
}

let keySequence = 0;

/** Rows have no id until they are saved, so the cards bring their own keys. */
function newRowKey(): string {
  keySequence += 1;
  return `row-${keySequence}`;
}

/**
 * Phone layout of a child table: one card per row, edited in a sheet with
 * the same widgets a form uses. Every edit goes straight to the form value,
 * exactly like typing into the desktop grid; "Done" only closes the sheet.
 */
export function TableCards(props: TableCardsProps): JSX.Element {
  const { def, controlId, columns, rows, locked, onChange } = props;
  const { t } = useUiText();
  const [keys, setKeys] = useState<string[]>(() => rows.map(newRowKey));
  const [editing, setEditing] = useState<{ key: string; isNew: boolean } | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const addButton = useRef<HTMLButtonElement>(null);
  /** Row whose sheet was open last: the focus returns to its card. */
  const lastEdited = useRef("");
  // A widget may write on blur, right before the sheet closes: later steps
  // of the same event need the rows it wrote, not the rendered ones.
  const latestRows = useRef(rows);
  useEffect(() => {
    latestRows.current = rows;
  });

  const rowKeys = rows.map((_, index) => keys[index] ?? `extra-${index}`);
  const editingIndex = editing === null ? -1 : rowKeys.indexOf(editing.key);
  const editingRow = rows[editingIndex];
  const { title, details } = cardColumns(columns);
  const sheetColumns = title === undefined ? details : [title, ...details];

  function commit(next: Row[], nextKeys: string[] = rowKeys): void {
    latestRows.current = next;
    setKeys(nextKeys);
    onChange(next);
  }

  function setCell(index: number, column: string, cell: unknown): void {
    commit(latestRows.current.map((row, at) => (at === index ? { ...row, [column]: cell } : row)));
  }

  function openSheet(key: string, isNew: boolean): void {
    lastEdited.current = key;
    setEditing({ key, isNew });
  }

  function addRow(): void {
    const key = newRowKey();
    commit([...latestRows.current, {}], [...rowKeys, key]);
    openSheet(key, true);
  }

  function removeRow(index: number): void {
    commit(
      latestRows.current.filter((_, at) => at !== index),
      rowKeys.filter((_, at) => at !== index),
    );
    setAnnouncement(t("ui.table.removed", { row: index + 1 }));
  }

  function moveRow(from: number, to: number): void {
    commit(moveItem(latestRows.current, from, to), moveItem(rowKeys, from, to));
    setAnnouncement(t("ui.table.moved", { from: from + 1, to: to + 1 }));
  }

  function closeSheet(): void {
    // Number fields write on blur, and unmounting a focused input never blurs it.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    if (editing?.isNew === true && isEmptyRow(latestRows.current[editingIndex])) {
      removeRow(editingIndex);
    }
    setEditing(null);
  }

  /** Back to the card the user came from, or to "Add row" when it is gone. */
  function restoreFocus(event: Event, key: string): void {
    event.preventDefault();
    (document.getElementById(`${controlId}-${key}`) ?? addButton.current)?.focus();
  }

  return (
    <div
      role="group"
      id={controlId}
      aria-label={fieldLabel(def)}
      aria-describedby={props.describedBy}
      className="flex w-full min-w-0 flex-col gap-2"
    >
      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("ui.table.empty")}</p>
      ) : (
        <ol className="flex flex-col gap-2">
          {rows.map((row, index) => {
            const key = rowKeys[index] ?? "";
            return (
              <li
                key={key}
                className="flex items-stretch rounded-md border border-input bg-background"
              >
                <button
                  type="button"
                  id={`${controlId}-${key}`}
                  onClick={() => openSheet(key, false)}
                  className="min-h-[44px] min-w-0 flex-1 rounded-md p-3 text-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <span className="sr-only">
                    {t(locked ? "ui.table.view_row" : "ui.table.edit_row", { row: index + 1 })}
                  </span>
                  <RowSummary {...props} row={row} />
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
                        if (document.getElementById(`${controlId}-${key}`) === null) {
                          restoreFocus(event, key);
                        }
                      }}
                    >
                      <DropdownMenuItem
                        disabled={index === 0}
                        onSelect={() => moveRow(index, index - 1)}
                      >
                        <ArrowUp aria-hidden="true" />
                        {t("ui.table.move_up")}
                      </DropdownMenuItem>
                      <DropdownMenuItem
                        disabled={index === rows.length - 1}
                        onSelect={() => moveRow(index, index + 1)}
                      >
                        <ArrowDown aria-hidden="true" />
                        {t("ui.table.move_down")}
                      </DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => removeRow(index)}>
                        <Trash2 aria-hidden="true" />
                        {t("ui.table.remove")}
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                )}
              </li>
            );
          })}
        </ol>
      )}
      {locked ? null : (
        <Button type="button" variant="outline" ref={addButton} onClick={addRow}>
          <Plus className="size-4" aria-hidden="true" />
          {t("ui.table.add")}
        </Button>
      )}
      <p role="status" className="sr-only">
        {announcement}
      </p>
      <Sheet
        open={editingRow !== undefined}
        onOpenChange={(open) => {
          if (!open) closeSheet();
        }}
      >
        <SheetContent
          side="bottom"
          aria-describedby={undefined}
          onOpenAutoFocus={(event) => {
            // Focusing the first field would open the keyboard over the sheet.
            event.preventDefault();
            if (event.currentTarget instanceof HTMLElement) event.currentTarget.focus();
          }}
          onCloseAutoFocus={(event) => restoreFocus(event, lastEdited.current)}
          className="flex max-h-[90dvh] flex-col gap-0 rounded-t-lg p-0"
        >
          <SheetHeader className="border-b border-border p-4 text-start">
            <SheetTitle>
              {t("ui.table.row_title", {
                table: fieldLabel(def),
                row: editingIndex + 1,
                count: rows.length,
              })}
            </SheetTitle>
          </SheetHeader>
          <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto overscroll-contain p-4">
            <ShowFieldLabels>
              {" "}
              {sheetColumns.map((column) => (
                <RowField
                  key={column.name}
                  entity={def.target ?? ""}
                  column={column}
                  value={editingRow?.[column.name] ?? null}
                  onChange={(cell) => setCell(editingIndex, column.name, cell)}
                  readOnly={locked || column.read_only === true}
                  formValues={{ ...props.formValues, ...editingRow }}
                  {...(props.locale === undefined ? {} : { locale: props.locale })}
                  {...props.columnExtras?.(column)}
                />
              ))}
            </ShowFieldLabels>
          </div>
          <div className="flex gap-2 border-t border-border p-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
            {locked ? null : (
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  removeRow(editingIndex);
                  setEditing(null);
                }}
              >
                <Trash2 className="size-4" aria-hidden="true" />
                {t("ui.table.remove")}
              </Button>
            )}
            <Button type="button" onClick={closeSheet} className="flex-1">
              {t("ui.table.done")}
            </Button>
          </div>
        </SheetContent>
      </Sheet>
    </div>
  );
}

function RowSummary({
  columns,
  row,
  locale,
  currency,
  columnExtras,
}: TableCardsProps & { row: Row }): JSX.Element {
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

type RowFieldProps = Omit<WidgetProps, "def"> &
  LinkWidgetExtra & { entity: string; column: FieldDef };

/** One column in the sheet: the widget a form would show for it. */
function RowField({ entity, column, ...widgetProps }: RowFieldProps): JSX.Element {
  const type = TEXT_ONLY_TYPES.has(column.type) ? "data" : column.type;
  const widget = useWidget(entity, column.name, type) ?? DataWidget;
  return (
    <ErrorBoundary name={`row-field:${column.name}`} resetKeys={[column.name]}>
      <WidgetOutlet {...widgetProps} def={column} widget={widget} />
    </ErrorBoundary>
  );
}

function WidgetOutlet({
  widget: Widget,
  ...props
}: WidgetProps &
  LinkWidgetExtra & { widget: ComponentType<WidgetProps & LinkWidgetExtra> }): JSX.Element {
  return <Widget {...props} />;
}
