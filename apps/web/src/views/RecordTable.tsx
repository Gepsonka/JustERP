import { choiceLabel, useI18n, type Document, type WorkflowDefinition } from "@justerp/engine";
import {
  Card,
  CardContent,
  Checkbox,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  StatusBadge,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@justerp/ui";
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, MoreHorizontal } from "lucide-react";
import { useMemo, type JSX } from "react";
import {
  badgeTone,
  displayValue,
  formatCellValue,
  initialsOf,
  recordName,
  type ColumnSpec,
  type ListRecord,
} from "./listColumns.js";
import { useTitledRecords } from "./useTitledRecords.js";

export interface RecordTableProps {
  specs: ColumnSpec[];
  workflow: WorkflowDefinition | null;
  records: ListRecord[];
  sorting: SortingState;
  onSortingChange: (sorting: SortingState) => void;
  selected: ReadonlySet<string>;
  onSelect: (id: string, checked: boolean) => void;
  onSelectAll: (checked: boolean) => void;
  onOpen: (id: string) => void;
}

/** Wide layout of a list: the table with sortable headers and row selection. */
export function RecordTable({
  specs,
  workflow,
  records,
  sorting,
  onSortingChange,
  selected,
  onSelect,
  onSelectAll,
  onOpen,
}: RecordTableProps): JSX.Element {
  const { t, language } = useI18n();
  const columns = useMemo<ColumnDef<Document>[]>(
    () =>
      specs.map((spec) => ({
        id: spec.field,
        header: spec.label,
        accessorFn: (row) => row[spec.field],
        cell: (info) => {
          const value = info.getValue();
          if (spec.type === "select" && typeof value === "string") {
            return (
              <StatusBadge tone={badgeTone(spec, value, workflow)}>
                {choiceLabel(spec.def, value)}
              </StatusBadge>
            );
          }
          return displayValue(spec.def, value, language);
        },
        enableSorting: spec.sortable,
      })),
    [specs, workflow, language],
  );
  const fields = useMemo(() => specs.flatMap(({ def }) => def ?? []), [specs]);
  const stored = useMemo(() => records.map(({ record }) => record), [records]);
  const data = useTitledRecords(fields, stored);
  const table = useReactTable({
    data,
    columns,
    getCoreRowModel: getCoreRowModel(),
    manualPagination: true,
    manualSorting: true,
    state: { sorting },
    onSortingChange: (updater) =>
      onSortingChange(typeof updater === "function" ? updater(sorting) : updater),
  });
  const rows = table.getRowModel().rows;
  const selectedCount = records.filter(({ id }) => selected.has(id)).length;
  const allSelected = selectedCount === records.length;
  const [titleSpec] = specs;

  return (
    <Card className="mt-3">
      <CardContent className="p-0">
        <Table>
          <TableHeader>
            {table.getHeaderGroups().map((group) => (
              <TableRow key={group.id} className="hover:bg-transparent">
                <TableHead className="h-10 w-10 border-b-2 border-border-strong bg-muted">
                  <Checkbox
                    checked={allSelected ? true : selectedCount > 0 ? "indeterminate" : false}
                    onCheckedChange={(checked) => onSelectAll(checked === true)}
                    aria-label={t("list.table.select_all")}
                  />
                </TableHead>
                {group.headers.map((header) => {
                  const sorted = header.column.getIsSorted();
                  return (
                    <TableHead
                      key={header.id}
                      scope="col"
                      aria-sort={
                        sorted === false ? undefined : sorted === "asc" ? "ascending" : "descending"
                      }
                      className="h-10 border-b-2 border-border-strong bg-muted"
                    >
                      {header.column.getCanSort() ? (
                        <button
                          type="button"
                          onClick={() => header.column.toggleSorting()}
                          className="inline-flex items-center gap-1 rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                          <span aria-hidden="true" className="inline-flex">
                            {sorted === "asc" ? (
                              <ArrowUp className="size-4" aria-hidden />
                            ) : sorted === "desc" ? (
                              <ArrowDown className="size-4" aria-hidden />
                            ) : null}
                          </span>
                        </button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </TableHead>
                  );
                })}
                <TableHead className="h-10 w-10 border-b-2 border-border-strong bg-muted">
                  <span className="sr-only">{t("list.table.row_actions")}</span>
                </TableHead>
              </TableRow>
            ))}
          </TableHeader>
          <TableBody>
            {rows.map((row, rowIndex) => {
              const id = records[rowIndex]?.id ?? row.id;
              const title =
                titleSpec === undefined ? id : formatCellValue(row.original[titleSpec.field]);
              return (
                <TableRow
                  key={row.id}
                  data-state={selected.has(id) ? "selected" : undefined}
                  tabIndex={0}
                  onClick={() => onOpen(id)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      onOpen(id);
                    }
                  }}
                  className="h-[52px] cursor-pointer data-[state=selected]:bg-primary-soft"
                >
                  <TableCell onClick={(event) => event.stopPropagation()}>
                    <Checkbox
                      checked={selected.has(id)}
                      onCheckedChange={(checked) => onSelect(id, checked === true)}
                      aria-label={t("list.table.select_row", { title })}
                    />
                  </TableCell>
                  {row.getVisibleCells().map((cell, cellIndex) => {
                    const raw = cell.getValue();
                    const numeric = typeof raw === "number";
                    const cellContent =
                      cellIndex === 0 ? (
                        <span className="flex items-center gap-3">
                          <span
                            aria-hidden="true"
                            className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary text-xs font-semibold text-primary-foreground"
                          >
                            {initialsOf(title)}
                          </span>
                          <span className="min-w-0">
                            <span className="block truncate font-medium">{title}</span>
                            <span className="block truncate text-xs text-muted-foreground">
                              {recordName(row.original, id)}
                            </span>
                          </span>
                        </span>
                      ) : (
                        flexRender(cell.column.columnDef.cell, cell.getContext())
                      );
                    return (
                      <TableCell
                        key={cell.id}
                        className={numeric ? "text-right tabular-nums" : undefined}
                      >
                        {cellContent}
                      </TableCell>
                    );
                  })}
                  <TableCell onClick={(event) => event.stopPropagation()}>
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <button
                          type="button"
                          aria-label={t("list.table.row_actions_for", { title })}
                          className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        >
                          <MoreHorizontal className="size-4" aria-hidden="true" />
                        </button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem onSelect={() => onOpen(id)}>
                          {t("list.table.open")}
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}
