import type { FieldDef, LayoutNode, WidgetProps } from "@justerp/engine";
import { type JSX, useMemo, useRef } from "react";
import { useUiText } from "../text.js";
import { useIsCompact } from "../use-media-query.js";
import { FieldShell, isLocked } from "./field.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";
import { gridColumns } from "./table-columns.js";
import { type RowErrors, TableCards, cardId } from "./TableCards.js";
import { TableGrid } from "./TableGrid.js";
import { TableRowSheet } from "./TableRowSheet.js";
import { TableTotals } from "./TableTotals.js";
import { type ChildRow, useTableRows } from "./useTableRows.js";

const NO_COLUMNS: FieldDef[] = [];

function asRows(value: unknown): ChildRow[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is ChildRow => typeof item === "object" && item !== null);
}

/** Extra props the form renderer passes; all optional. */
export interface TableWidgetExtra {
  /**
   * Search and title callbacks for the link columns. Pass the same function
   * every time: a new one renders every row again.
   */
  columnExtras?: (column: FieldDef) => LinkWidgetExtra;
  /** The form view's `column` nodes below this field: what the grid shows. */
  viewColumns?: LayoutNode[];
  /** Amount fields of the parent document to show below the rows. */
  totals?: FieldDef[];
  /** Validation messages by row and column. */
  rowErrors?: RowErrors;
  /** Called when a row is opened for editing and when it is closed. */
  onEditingChange?: (editing: boolean) => void;
  /** True while the rows have edits the server has not totalled yet. */
  totalsStale?: boolean;
}

/**
 * Child rows of a `table` field, with the document's totals below them. Wide
 * screens show a grid to type into, phones one card per row; in both, a sheet
 * holds every column of a row. Columns come from `options.fields`.
 */
export function TableWidget(props: WidgetProps & TableWidgetExtra): JSX.Element {
  const { def, value, onChange, error } = props;
  const { t } = useUiText();
  const compact = useIsCompact();
  const locked = isLocked(def, props);
  const columns = Array.isArray(def.options?.fields) ? def.options.fields : NO_COLUMNS;
  const { viewColumns } = props;
  const shown = useMemo(() => gridColumns(columns, viewColumns), [columns, viewColumns]);
  const rows = asRows(value);
  const table = useTableRows({
    rows,
    columns,
    onChange,
    onEditingChange: props.onEditingChange,
  });
  const { actions, openIndex } = table;
  const openKey = table.keys[openIndex] ?? "";
  const addButton = useRef<HTMLButtonElement>(null);
  /** Where the focus was when a row of the grid was opened. */
  const opener = useRef<Element | null>(null);
  const currency =
    typeof props.formValues?.currency_code === "string"
      ? props.formValues.currency_code
      : undefined;

  if (columns.length === 0) {
    return (
      <FieldShell def={def} error={error}>
        {() => <p className="text-sm text-muted-foreground">{t("ui.table.no_columns")}</p>}
      </FieldShell>
    );
  }

  const view = {
    columns,
    ...(props.locale === undefined ? {} : { locale: props.locale }),
    ...(currency === undefined ? {} : { currency }),
    ...(props.columnExtras === undefined ? {} : { columnExtras: props.columnExtras }),
  };
  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => {
        /** Back to where the person came from, or to "Add row" when it is gone. */
        const restoreFocus = (event: Event, key: string): void => {
          event.preventDefault();
          const cell = opener.current?.isConnected === true ? opener.current : null;
          const target = document.getElementById(cardId(controlId, key)) ?? cell;
          (target instanceof HTMLElement ? target : addButton.current)?.focus();
        };
        const shared = { ...view, def, controlId, describedBy, rows, table, addButton };
        return (
          <div className="flex w-full min-w-0 flex-col gap-3">
            {compact ? (
              <TableCards
                {...shared}
                shown={shown}
                locked={locked}
                rowErrors={props.rowErrors}
                onGone={restoreFocus}
              />
            ) : (
              <TableGrid
                {...shared}
                shown={shown}
                // A save must not swap the controls for text and back.
                locked={props.readOnly === true || def.read_only === true}
                busy={props.disabled === true}
                rowErrors={props.rowErrors}
                onOpenRow={(from) => {
                  opener.current = from;
                }}
              />
            )}
            <TableTotals
              totals={props.totals ?? []}
              values={props.formValues ?? {}}
              currency={currency}
              locale={props.locale}
              stale={props.totalsStale === true}
            />
            <p role="status" className="sr-only">
              {table.announcement}
            </p>
            <TableRowSheet
              {...view}
              locked={locked}
              def={def}
              row={rows[openIndex]}
              index={openIndex}
              count={rows.length}
              errors={props.rowErrors?.[openIndex]}
              formValues={props.formValues}
              onCell={(column, cell) => actions.setCell(openKey, column, cell)}
              onRemove={() => {
                actions.removeRow(openKey);
                actions.closeRow();
              }}
              onClose={actions.closeRow}
              onClosed={(event) => restoreFocus(event, table.lastOpened)}
            />
          </div>
        );
      }}
    </FieldShell>
  );
}
