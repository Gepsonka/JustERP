import type { FieldDef, LayoutNode, WidgetProps } from "@justerp/engine";
import { type JSX, useEffect, useMemo, useRef, useSyncExternalStore } from "react";
import { useUiText } from "../text.js";
import { useIsCompact } from "../use-media-query.js";
import { FieldShell, isLocked } from "./field.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";
import { amountCurrency, inCurrency } from "./NumberWidget.js";
import { linkId, linkProblem, type PendingLink } from "./pending-links.js";
import { PendingLinksScope, useLinkOwner, usePendingLinks } from "./PendingLinksScope.js";
import { gridColumns } from "./table-columns.js";
import { type RowErrors, TableCards, cardId } from "./TableCards.js";
import { TableGrid } from "./TableGrid.js";
import { TableRowSheet } from "./TableRowSheet.js";
import { TableTotals } from "./TableTotals.js";
import { type ChildRow, type TableRows, useTableRows } from "./useTableRows.js";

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
  /** Name of the total that stands out. */
  headlineTotal?: string;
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
  return (
    <PendingLinksScope>
      <TableField {...props} />
    </PendingLinksScope>
  );
}

function TableField(props: WidgetProps & TableWidgetExtra): JSX.Element {
  const { def, value, onChange, error } = props;
  const { t } = useUiText();
  const compact = useIsCompact();
  const locked = isLocked(def, props);
  const allColumns = Array.isArray(def.options?.fields) ? def.options.fields : NO_COLUMNS;
  // As text, so that typing elsewhere in the form does not render every row again.
  const currencies = allColumns
    .map((column) => amountCurrency(column, props.formValues) ?? "")
    .join();
  const columns = useMemo(() => {
    const codes = currencies.split(",");
    return allColumns.map((column, index) => inCurrency(column, codes[index]));
  }, [allColumns, currencies]);
  const { viewColumns } = props;
  const shown = useMemo(() => gridColumns(columns, viewColumns), [columns, viewColumns]);
  const rows = asRows(value);
  const links = usePendingLinks();
  const table = useTableRows({
    rows,
    columns,
    onChange,
    hasTypedLink: (key) => links.hasRow(def.name, key),
    onEditingChange: props.onEditingChange,
  });
  const { actions, openIndex } = table;
  const typedLinks = useTypedLinks(def.name, table);
  const rowErrors = withTypedLinks(props.rowErrors, typedLinks, table.keys, (link) =>
    linkProblem(t, link),
  );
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
                rowErrors={rowErrors}
                onGone={restoreFocus}
              />
            ) : (
              <TableGrid
                {...shared}
                shown={shown}
                // A save must not swap the controls for text and back.
                locked={props.readOnly === true || def.read_only === true}
                busy={props.disabled === true}
                rowErrors={rowErrors}
                onOpenRow={(from) => {
                  opener.current = from;
                }}
              />
            )}
            <TableTotals
              totals={props.totals ?? []}
              headline={props.headlineTotal}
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
              errors={rowErrors?.[openIndex]}
              rowKey={openKey}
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

/** The typed links of this table that wait for their record; the table owns them. */
function useTypedLinks(name: string, { actions, startedKey }: TableRows): PendingLink[] {
  const links = usePendingLinks();
  useLinkOwner(name, {
    read: ({ field, row }) => {
      const cell = actions.readCell(row?.key ?? "", field);
      return cell === undefined ? undefined : linkId(cell);
    },
    write: ({ field, row }, id) => actions.typeCell(row?.key ?? "", field, id),
  });
  const all = useSyncExternalStore(links.subscribe, links.all);
  const typed = useMemo(
    () => [...all.values()].filter(({ place }) => place.row?.table === name),
    [all, name],
  );
  // There is something in the started row now: it counts, with its number and
  // its problems, and Enter may start the next one.
  const started = typed.some(({ place }) => place.row?.key === startedKey);
  useEffect(() => {
    if (started && startedKey !== null) actions.keepRow(startedKey);
  }, [started, startedKey, actions]);
  return typed;
}

/** The form's messages, with what is wrong with a typed link in place of "is required". */
function withTypedLinks(
  errors: RowErrors | undefined,
  typed: PendingLink[],
  keys: string[],
  problemOf: (link: PendingLink) => string | null,
): RowErrors | undefined {
  if (typed.length === 0) return errors;
  const all = [...(errors ?? [])];
  for (const link of typed) {
    const { place } = link;
    const at = keys.indexOf(place.row?.key ?? "");
    if (at === -1) continue;
    const others = Object.entries(all[at] ?? {}).filter(([column]) => column !== place.field);
    const problem = problemOf(link);
    all[at] = Object.fromEntries(problem === null ? others : [...others, [place.field, problem]]);
  }
  return all;
}
