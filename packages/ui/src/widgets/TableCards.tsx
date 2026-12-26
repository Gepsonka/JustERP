import { type FieldDef, fieldLabel } from "@justerp/engine";
import { Plus } from "lucide-react";
import { type JSX, useEffect, useRef, useState } from "react";
import { Button } from "../components/ui/button.js";
import { useUiText } from "../text.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";
import { isEmptyRow, moveItem } from "./table-columns.js";
import { TableRowCard } from "./TableRowCard.js";
import { TableRowSheet } from "./TableRowSheet.js";

export type ChildRow = Record<string, unknown>;

/** What a row needs to be shown, as a card or in the sheet. */
export interface RowViewProps {
  columns: FieldDef[];
  locked: boolean;
  locale?: string;
  /** Currency of the parent document. */
  currency?: string;
  /** Callbacks a link column needs to search and to show titles. */
  columnExtras?: (column: FieldDef) => LinkWidgetExtra;
}

export interface TableCardsProps extends RowViewProps {
  def: FieldDef;
  controlId: string;
  describedBy: string | undefined;
  rows: ChildRow[];
  /** Values of the parent document, offered to the column widgets. */
  formValues?: Record<string, unknown>;
  /** Validation messages by row and column. */
  rowErrors?: RowErrors;
  onChange: (rows: ChildRow[]) => void;
  /** Tells whether a row is open for editing. */
  onEditingChange: (editing: boolean) => void;
}

/** Message per column for each row, `undefined` for rows without a problem. */
export type RowErrors = (Record<string, string> | undefined)[];

let keySequence = 0;

/** Key for a row that is not saved yet and so has no id. */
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
  // Several writes may happen before the next render (a widget that writes on
  // blur, right before the sheet closes): each needs the rows of the last one.
  const latestRows = useRef(rows);
  useEffect(() => {
    latestRows.current = rows;
  });

  // A saved row is known by its id, never by its place: the server may add or
  // remove rows above the one that is open.
  const rowKeys = rows.map((row, index) =>
    typeof row.id === "string" ? `id-${row.id}` : (keys[index] ?? `extra-${index}`),
  );
  const editingIndex = editing === null ? -1 : rowKeys.indexOf(editing.key);
  const editingRow = rows[editingIndex];
  const isEditing = editingRow !== undefined;
  const { onEditingChange } = props;
  useEffect(() => {
    if (!isEditing) return;
    onEditingChange(true);
    return () => onEditingChange(false);
  }, [isEditing, onEditingChange]);

  function commit(next: ChildRow[], nextKeys: string[] = rowKeys): void {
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
    // A widget that writes on blur would lose its value: unmounting a focused
    // input never blurs it.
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

  const view: RowViewProps = {
    columns,
    locked,
    ...(props.locale === undefined ? {} : { locale: props.locale }),
    ...(props.currency === undefined ? {} : { currency: props.currency }),
    ...(props.columnExtras === undefined ? {} : { columnExtras: props.columnExtras }),
  };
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
              <TableRowCard
                key={key}
                {...view}
                row={row}
                index={index}
                count={rows.length}
                buttonId={`${controlId}-${key}`}
                problems={Object.values(props.rowErrors?.[index] ?? {})}
                onOpen={() => openSheet(key, false)}
                onMove={(to) => moveRow(index, to)}
                onRemove={() => removeRow(index)}
                onGone={(event) => restoreFocus(event, key)}
              />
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
      <TableRowSheet
        {...view}
        def={def}
        row={editingRow}
        index={editingIndex}
        count={rows.length}
        errors={props.rowErrors?.[editingIndex]}
        formValues={props.formValues}
        onCell={(column, cell) => setCell(editingIndex, column, cell)}
        onRemove={() => {
          removeRow(editingIndex);
          setEditing(null);
        }}
        onClose={closeSheet}
        onClosed={(event) => restoreFocus(event, lastEdited.current)}
      />
    </div>
  );
}
