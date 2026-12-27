import { type FieldDef, fieldLabel } from "@justerp/engine";
import { Plus } from "lucide-react";
import type { JSX, RefObject } from "react";
import { Button } from "../components/ui/button.js";
import { useUiText } from "../text.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";
import { LinkRow } from "./PendingLinksScope.js";
import type { GridColumn } from "./table-columns.js";
import { TableRowCard } from "./TableRowCard.js";
import type { ChildRow, TableRows } from "./useTableRows.js";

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
  /** The columns the view chose, for the cards; the sheet has them all. */
  shown: GridColumn[];
  controlId: string;
  describedBy: string | undefined;
  rows: ChildRow[];
  table: TableRows;
  /** Validation messages by row and column. */
  rowErrors?: RowErrors;
  addButton: RefObject<HTMLButtonElement | null>;
  /** The focus needs a place because this row's card may be gone. */
  onGone: (event: Event, key: string) => void;
}

/** Message per column for each row, `undefined` for rows without a problem. */
export type RowErrors = (Record<string, string> | undefined)[];

/**
 * Phone layout of a child table: one card per row, edited in a sheet with
 * the same widgets a form uses. Every edit goes straight to the form value,
 * exactly like typing into the desktop grid; "Done" only closes the sheet.
 */
export function TableCards(props: TableCardsProps): JSX.Element {
  const { def, controlId, rows, table, locked, addButton, onGone } = props;
  const { actions } = table;
  const { t } = useUiText();
  const view: RowViewProps = {
    columns: props.shown.map((column) => column.def),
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
            const key = table.keys[index] ?? "";
            return (
              <LinkRow key={key} table={def.name} rowKey={key}>
                <TableRowCard
                  {...view}
                  row={row}
                  index={index}
                  count={rows.length}
                  buttonId={cardId(controlId, key)}
                  problems={Object.values(props.rowErrors?.[index] ?? {})}
                  onOpen={() => actions.openRow(key)}
                  onMove={(to) => actions.moveRow(key, to - index)}
                  onRemove={() => actions.removeRow(key)}
                  onGone={(event) => onGone(event, key)}
                />
              </LinkRow>
            );
          })}
        </ol>
      )}
      {locked ? null : (
        <Button
          type="button"
          variant="outline"
          ref={addButton}
          onClick={actions.addRow}
          className="h-auto max-w-full whitespace-normal"
        >
          <Plus className="size-4" aria-hidden="true" />
          {t("ui.table.add")}
        </Button>
      )}
    </div>
  );
}

/** Id of the button that opens a row's card. */
export function cardId(controlId: string, key: string): string {
  return `${controlId}-${key}`;
}
