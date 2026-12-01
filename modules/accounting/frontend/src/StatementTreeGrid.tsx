import { useI18n } from "@justerp/engine";
import {
  Button,
  Table,
  TableBody,
  TableCell,
  TableFooter,
  TableHead,
  TableHeader,
  TableRow,
  cn,
} from "@justerp/ui";
import { ArrowUpRight, ChevronDown, ChevronRight } from "lucide-react";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type JSX,
  type KeyboardEvent,
  type ReactNode,
} from "react";

/** One numeric statement column; grouped columns share a period header. */
export interface StatementColumn<T> {
  key: string;
  label: string;
  /** Group heading above this column (one row of grouped headers). */
  group?: string;
  align?: "start" | "end";
  render: (row: StatementTreeRow<T>) => ReactNode;
}

/** One flattened tree row in display order (parents before children). */
export interface StatementTreeRow<T> {
  key: string;
  parent: string | null;
  depth: number;
  isGroup: boolean;
  code: string | null;
  label: string;
  accountId: string | null;
  data: T;
}

export interface StatementTreeGridProps<T> {
  ariaLabel: string;
  rows: StatementTreeRow<T>[];
  columns: StatementColumn<T>[];
  emptyLabel: string;
  footerRows?: ReactNode[][];
  onDrillDown?: (row: StatementTreeRow<T>) => void;
  /** Rows that should stand out (totals/section subtotals). */
  rowClassName?: (row: StatementTreeRow<T>) => string | undefined;
}

/**
 * Accessible statement tree grid: rows follow the account tree, groups
 * expand and collapse, and exactly one row is in the tab order with
 * ArrowUp/Down/Left/Right/Home/End roving focus. The table uses the valid
 * `treegrid` pattern (rows and gridcells, `aria-level`, `aria-expanded`)
 * instead of a listbox, so keyboard and screen-reader behaviour is the
 * standard grid one.
 */
export function StatementTreeGrid<T>({
  ariaLabel,
  rows,
  columns,
  emptyLabel,
  footerRows,
  onDrillDown,
  rowClassName,
}: StatementTreeGridProps<T>): JSX.Element {
  const { t } = useI18n();
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const [focusedKey, setFocusedKey] = useState<string | null>(null);
  const refs = useRef(new Map<string, HTMLTableRowElement>());

  const groups = useMemo(() => {
    const result: { label: string | null; columns: StatementColumn<T>[] }[] = [];
    for (const column of columns) {
      const label = column.group ?? null;
      const last = result[result.length - 1];
      if (last?.label === label) last.columns.push(column);
      else result.push({ label, columns: [column] });
    }
    return result;
  }, [columns]);

  const visible = useMemo(() => {
    const hidden = new Set<string>();
    const result: StatementTreeRow<T>[] = [];
    for (const row of rows) {
      if (row.parent !== null && hidden.has(row.parent)) {
        hidden.add(row.key);
        continue;
      }
      result.push(row);
      if (row.isGroup && collapsed.has(row.key)) hidden.add(row.key);
    }
    return result;
  }, [rows, collapsed]);

  useEffect(() => {
    const first = visible[0]?.key ?? null;
    if (first === null) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      if (focusedKey !== null) setFocusedKey(null);
      return;
    }
    if (focusedKey === null || !visible.some((row) => row.key === focusedKey)) {
      setFocusedKey(first);
    }
  }, [visible, focusedKey]);

  const focusRow = (key: string | undefined): void => {
    if (key === undefined) return;
    setFocusedKey(key);
    refs.current.get(key)?.focus();
  };

  const toggle = (key: string): void => {
    setCollapsed((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTableRowElement>, index: number): void => {
    const row = visible[index];
    if (row === undefined) return;
    const next = visible[index + 1];
    const previous = visible[index - 1];
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        focusRow(next?.key);
        break;
      case "ArrowUp":
        event.preventDefault();
        focusRow(previous?.key);
        break;
      case "Home":
        event.preventDefault();
        focusRow(visible[0]?.key);
        break;
      case "End":
        event.preventDefault();
        focusRow(visible[visible.length - 1]?.key);
        break;
      case "ArrowRight":
        event.preventDefault();
        if (row.isGroup && collapsed.has(row.key)) toggle(row.key);
        else focusRow(next?.key);
        break;
      case "ArrowLeft":
        event.preventDefault();
        if (row.isGroup && !collapsed.has(row.key)) toggle(row.key);
        else if (row.parent !== null) focusRow(row.parent);
        break;
      case "Enter":
        if (row.accountId !== null && onDrillDown !== undefined) {
          event.preventDefault();
          onDrillDown(row);
        } else if (row.isGroup) {
          event.preventDefault();
          toggle(row.key);
        }
        break;
      case " ":
        if (row.isGroup) {
          event.preventDefault();
          toggle(row.key);
        }
        break;
      default:
        break;
    }
  };

  const hasGroups = columns.some((column) => column.group !== undefined);
  const groupedColumns = columns.filter((column) => column.group !== undefined);
  return (
    <div className="overflow-x-auto">
      <Table role="treegrid" aria-label={ariaLabel} className="print:text-xs">
        <TableHeader>
          {hasGroups ? (
            <>
              <TableRow role="row">
                <TableHead role="columnheader" rowSpan={2} className="pe-4 font-medium">
                  {t("accounting.statements.code")}
                </TableHead>
                <TableHead role="columnheader" rowSpan={2} className="pe-4 font-medium">
                  {t("accounting.statements.account")}
                </TableHead>
                {groups.map((group, index) =>
                  group.label === null ? (
                    <TableHead
                      // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                      key={`ungrouped-${index}`}
                      role="columnheader"
                      rowSpan={2}
                      className="pe-4 text-end font-medium"
                    >
                      {group.columns[0]?.label}
                    </TableHead>
                  ) : (
                    <TableHead
                      // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                      key={`group-${index}`}
                      role="columnheader"
                      colSpan={group.columns.length}
                      className="pe-4 text-center font-medium"
                    >
                      {group.label}
                    </TableHead>
                  ),
                )}
              </TableRow>
              {groupedColumns.length > 0 ? (
                <TableRow role="row">
                  {groupedColumns.map((column) => (
                    <TableHead
                      key={column.key}
                      role="columnheader"
                      className={
                        column.align === "start" ? "pe-4 font-medium" : "pe-4 text-end font-medium"
                      }
                    >
                      {column.label}
                    </TableHead>
                  ))}
                </TableRow>
              ) : null}
            </>
          ) : (
            <TableRow role="row">
              <TableHead role="columnheader" className="pe-4 font-medium">
                {t("accounting.statements.code")}
              </TableHead>
              <TableHead role="columnheader" className="pe-4 font-medium">
                {t("accounting.statements.account")}
              </TableHead>
              {columns.map((column) => (
                <TableHead
                  key={column.key}
                  role="columnheader"
                  className={
                    column.align === "start" ? "pe-4 font-medium" : "pe-4 text-end font-medium"
                  }
                >
                  {column.label}
                </TableHead>
              ))}
            </TableRow>
          )}
        </TableHeader>
        <TableBody>
          {visible.map((row, index) => {
            const expanded = row.isGroup ? !collapsed.has(row.key) : undefined;
            return (
              <TableRow
                key={row.key}
                role="row"
                aria-level={row.depth + 1}
                aria-expanded={expanded}
                tabIndex={row.key === focusedKey ? 0 : -1}
                data-row-key={row.key}
                ref={(node) => {
                  if (node === null) refs.current.delete(row.key);
                  else refs.current.set(row.key, node);
                }}
                onFocus={() => setFocusedKey(row.key)}
                onKeyDown={(event) => onKeyDown(event, index)}
                className={cn(
                  rowClassName?.(row),
                  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                )}
              >
                <TableCell role="gridcell" className="pe-4 font-mono text-xs text-muted-foreground">
                  {row.code ?? ""}
                </TableCell>
                <TableCell role="gridcell" className="pe-4">
                  <div
                    className="flex items-center gap-1"
                    style={{ paddingInlineStart: `${row.depth * 1.25}rem` }}
                  >
                    {row.isGroup ? (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-6 shrink-0"
                        tabIndex={-1}
                        aria-expanded={expanded}
                        aria-label={
                          expanded === true
                            ? t("accounting.statements.collapse", { account: row.label })
                            : t("accounting.statements.expand", { account: row.label })
                        }
                        onClick={() => toggle(row.key)}
                      >
                        {expanded === true ? (
                          <ChevronDown aria-hidden className="size-4" />
                        ) : (
                          <ChevronRight aria-hidden className="size-4" />
                        )}
                      </Button>
                    ) : (
                      <span aria-hidden className="inline-block size-6 shrink-0" />
                    )}
                    {row.accountId !== null && onDrillDown !== undefined ? (
                      <Button
                        type="button"
                        variant="link"
                        className="h-auto justify-start p-0 text-start font-normal"
                        tabIndex={-1}
                        aria-label={t("accounting.statements.open_entries", { account: row.label })}
                        onClick={() => onDrillDown(row)}
                      >
                        {row.label}
                        <ArrowUpRight aria-hidden className="ms-1 size-3" />
                      </Button>
                    ) : (
                      <span>{row.label}</span>
                    )}
                  </div>
                </TableCell>
                {columns.map((column) => (
                  <TableCell
                    key={column.key}
                    role="gridcell"
                    className={column.align === "start" ? "pe-4" : "pe-4 text-end tabular-nums"}
                  >
                    {column.render(row)}
                  </TableCell>
                ))}
              </TableRow>
            );
          })}
          {visible.length === 0 ? (
            <TableRow role="row">
              <TableCell role="gridcell" colSpan={2 + columns.length}>
                <p role="status">{emptyLabel}</p>
              </TableCell>
            </TableRow>
          ) : null}
        </TableBody>
        {footerRows !== undefined && footerRows.length > 0 ? (
          <TableFooter>
            {footerRows.map((cells, index) => (
              // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
              <TableRow key={`footer-${index}`} role="row" className="font-semibold">
                {cells.map((cell, cellIndex) => (
                  <TableCell
                    // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                    key={`footer-${index}-${cellIndex}`}
                    role="gridcell"
                    className={cellIndex < 2 ? "pe-4" : "pe-4 text-end tabular-nums"}
                  >
                    {cell}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableFooter>
        ) : null}
      </Table>
    </div>
  );
}
