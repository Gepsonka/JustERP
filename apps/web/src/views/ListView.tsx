import { useDeferredValue, useMemo, useState } from "react";
import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import { ArrowDown, ArrowUp } from "lucide-react";
import { fieldLabel } from "@justerp/engine";
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import type { Document, EntityMeta, FieldDef, LayoutNode } from "@justerp/engine";
import { useDocumentList, useEntityMeta, useEntityView } from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";

interface ColumnSpec {
  field: string;
  label: string;
  sortable: boolean;
}

function findTable(nodes: LayoutNode[]): LayoutNode[] | null {
  for (const node of nodes) {
    if ("table" in node) return node.children ?? [];
    if ("tab" in node || "section" in node) {
      const found = findTable(node.children ?? []);
      if (found !== null) return found;
    }
  }
  return null;
}

function fieldByName(meta: EntityMeta, name: string): FieldDef | undefined {
  return meta.fields.find((field) => field.name === name);
}

/** Columns from the list layout, falling back to `in_list_view` fields. */
function columnSpecs(meta: EntityMeta, layout: LayoutNode[] | null): ColumnSpec[] {
  if (layout !== null) {
    const tableChildren = findTable(layout);
    if (tableChildren !== null) {
      const specs: ColumnSpec[] = [];
      for (const child of tableChildren) {
        if ("column" in child) {
          const def = fieldByName(meta, child.column.field);
          if (def === undefined) continue;
          specs.push({
            field: def.name,
            label: child.column.label ?? fieldLabel(def),
            sortable: def.storage !== "custom",
          });
        }
      }
      if (specs.length > 0) return specs;
    }
  }
  return meta.fields
    .filter((field) => field.in_list_view === true)
    .map((field) => ({
      field: field.name,
      label: fieldLabel(field),
      sortable: field.storage !== "custom",
    }));
}

/** Generic cell text: no per-field special cases, select values stay plain. */
export function formatCellValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map((item) => formatCellValue(item)).join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** Surface the server message (notably 403 titles) in the error path. */
function queryErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unknown error";
}

interface ChoiceOption {
  value: string;
  label: string;
}

/** Normalize `options.choices`: entries may be bare strings or {value,label}. */
function choiceOptions(field: FieldDef): ChoiceOption[] {
  return (field.options?.choices ?? []).map((choice) =>
    typeof choice === "string"
      ? { value: choice, label: choice }
      : { value: choice.value, label: choice.label ?? choice.value },
  );
}

/** Quick filters (`in_filter`): selects match exactly, everything else contains. */
function buildFilters(
  meta: EntityMeta,
  inputs: Record<string, string>,
): Record<string, unknown> | undefined {
  const conditions: Record<string, unknown>[] = [];
  for (const field of meta.fields) {
    if (field.in_filter !== true) continue;
    const raw = (inputs[field.name] ?? "").trim();
    if (raw === "") continue;
    if (field.type === "select") {
      conditions.push({ field: field.name, op: "=", value: raw });
    } else {
      conditions.push({ field: field.name, op: "like", value: `%${raw}%` });
    }
  }
  if (conditions.length === 0) return undefined;
  return conditions.length === 1 && conditions[0] !== undefined
    ? (conditions[0] as Record<string, unknown>)
    : { and: conditions };
}

export interface ListViewProps {
  entity: string;
}

/** Metadata-driven list: columns, filters and sort all come from metadata. */
export function ListView({ entity }: ListViewProps): JSX.Element {
  const metaQuery = useEntityMeta(entity);
  const viewQuery = useEntityView(entity, "list");
  // Live updates arrive as invalidation hints and refetch through the API.
  useRealtimeInvalidation({ entities: [entity] });
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [sorting, setSorting] = useState<SortingState>([]);
  const deferredInputs = useDeferredValue(inputs);
  const deferredSorting = useDeferredValue(sorting);

  const meta = metaQuery.data?.data;
  const layout = viewQuery.data?.data.layout ?? null;

  const specs = useMemo<ColumnSpec[]>(
    () => (meta === undefined ? [] : columnSpecs(meta, layout)),
    [meta, layout],
  );

  const tableNode = useMemo<{
    default_sort_field?: string;
    default_sort_direction?: string;
  } | null>(() => {
    function find(
      nodes: LayoutNode[],
    ): { default_sort_field?: string; default_sort_direction?: string } | null {
      for (const node of nodes) {
        if ("table" in node) return node.table;
        if ("tab" in node || "section" in node) {
          const found = find(node.children ?? []);
          if (found !== null) return found;
        }
      }
      return null;
    }
    return layout === null ? null : find(layout);
  }, [layout]);

  const orderBy = useMemo<string | undefined>(() => {
    const [first] = deferredSorting;
    if (first !== undefined) return `${first.desc ? "-" : ""}${first.id}`;
    if (tableNode?.default_sort_field !== undefined && tableNode.default_sort_field !== "") {
      const prefix = tableNode.default_sort_direction === "desc" ? "-" : "";
      return `${prefix}${tableNode.default_sort_field}`;
    }
    return undefined;
  }, [deferredSorting, tableNode]);

  const filters = useMemo<Record<string, unknown> | undefined>(
    () => (meta === undefined ? undefined : buildFilters(meta, deferredInputs)),
    [meta, deferredInputs],
  );

  // NB: on query error `data` stays `undefined`, so the error branch must
  // come first — otherwise a 403 hangs on "Loading…" instead of rendering.
  if (metaQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load {entity}.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(metaQuery.error)}</p>
        <button type="button" onClick={() => void metaQuery.refetch()}>
          Retry
        </button>
      </div>
    );
  }
  if (metaQuery.isPending || meta === undefined) {
    return <p role="status">Loading…</p>;
  }

  const filterFields = meta.fields.filter((field) => field.in_filter === true);
  const resetKey = JSON.stringify({ f: filters ?? null, o: orderBy ?? null });

  return (
    <section aria-label={meta.label}>
      <div className="mb-3 flex items-center justify-between gap-2">
        <h1 className="text-lg font-semibold">{meta.label}</h1>
        <NewButton entity={entity} />
      </div>
      {filterFields.length > 0 && (
        <form
          aria-label="Filters"
          className="mb-3 flex flex-wrap gap-2"
          onSubmit={(event) => event.preventDefault()}
        >
          {filterFields.map((field) => (
            <label key={field.name} className="flex flex-col gap-1 text-sm">
              {fieldLabel(field)}
              {field.type === "select" ? (
                <select
                  value={inputs[field.name] ?? ""}
                  onChange={(event) => {
                    const value = event.target.value;
                    setInputs((prev) => ({ ...prev, [field.name]: value }));
                  }}
                  className="rounded-md border border-input bg-background px-2 py-1"
                >
                  <option value="">All</option>
                  {choiceOptions(field).map((choice) => (
                    <option key={choice.value} value={choice.value}>
                      {choice.label ?? choice.value}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  type="search"
                  value={inputs[field.name] ?? ""}
                  placeholder={`Search ${fieldLabel(field)}`}
                  onChange={(event) => {
                    const value = event.target.value;
                    setInputs((prev) => ({ ...prev, [field.name]: value }));
                  }}
                  className="rounded-md border border-input bg-background px-2 py-1"
                />
              )}
            </label>
          ))}
        </form>
      )}
      <ListTable
        key={`${entity}:${resetKey}`}
        entity={entity}
        entityLabel={meta.label}
        specs={specs}
        filters={filters}
        orderBy={orderBy}
        sorting={sorting}
        onSortingChange={setSorting}
      />
    </section>
  );
}

function NewButton({ entity }: { entity: string }): JSX.Element {
  const navigate = useNavigate();
  return (
    <button
      type="button"
      onClick={() => void navigate(`/app/${entity}/new`)}
      className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground"
    >
      New
    </button>
  );
}

interface ListTableProps {
  entity: string;
  /** Entity label for the empty state ("No Customer records found."). */
  entityLabel: string;
  specs: ColumnSpec[];
  filters: Record<string, unknown> | undefined;
  orderBy: string | undefined;
  sorting: SortingState;
  onSortingChange: (sorting: SortingState) => void;
}

function ListTable({
  entity,
  entityLabel,
  specs,
  filters,
  orderBy,
  sorting,
  onSortingChange,
}: ListTableProps): JSX.Element {
  const navigate = useNavigate();
  const [cursor, setCursor] = useState<string | null>(null);
  const [previous, setPrevious] = useState<(string | null)[]>([]);

  const listQuery = useDocumentList(entity, { filters, orderBy, limit: 20, cursor });

  const columns = useMemo<ColumnDef<Document>[]>(
    () =>
      specs.map((spec) => ({
        id: spec.field,
        header: spec.label,
        accessorFn: (row) => row[spec.field],
        cell: (info) => formatCellValue(info.getValue()),
        enableSorting: spec.sortable,
      })),
    [specs],
  );

  const table = useReactTable({
    data: listQuery.data?.items ?? [],
    columns,
    getCoreRowModel: getCoreRowModel(),
    manualPagination: true,
    manualSorting: true,
    state: { sorting },
    onSortingChange: (updater) => {
      const next = typeof updater === "function" ? updater(sorting) : updater;
      setCursor(null);
      setPrevious([]);
      onSortingChange(next);
    },
  });

  function openDocument(id: unknown): void {
    if (typeof id === "string" && id !== "") {
      navigate(`/app/${entity}/${encodeURIComponent(id)}`);
    }
  }

  if (listQuery.isPending) {
    return <p role="status">Loading records…</p>;
  }
  if (listQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load records.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(listQuery.error)}</p>
        <button type="button" onClick={() => void listQuery.refetch()}>
          Retry
        </button>
      </div>
    );
  }

  const items = listQuery.data.items;
  const nextCursor = listQuery.data.next_cursor;

  return (
    <div>
      {items.length === 0 ? (
        <div className="flex flex-col items-start gap-2 py-6">
          <p role="status" className="text-sm text-muted-foreground">
            No {entityLabel} records found.
          </p>
          <NewButton entity={entity} />
        </div>
      ) : (
        <div className="overflow-auto rounded-md border border-border">
          <table className="w-full min-w-[640px] border-collapse text-sm">
            <thead>
              {table.getHeaderGroups().map((group) => (
                <tr key={group.id}>
                  {group.headers.map((header) => {
                    const sorted = header.column.getIsSorted();
                    return (
                      <th
                        key={header.id}
                        scope="col"
                        aria-sort={
                          sorted === false
                            ? undefined
                            : sorted === "asc"
                              ? "ascending"
                              : "descending"
                        }
                        className="border-b border-border bg-muted px-3 py-2 text-left font-medium"
                      >
                        {header.column.getCanSort() ? (
                          <button
                            type="button"
                            onClick={() => header.column.toggleSorting()}
                            className="inline-flex items-center gap-1"
                          >
                            {flexRender(header.column.columnDef.header, header.getContext())}
                            <span aria-hidden="true" className="inline-flex">
                              {sorted === "asc" ? (
                                <ArrowUp className="size-4" aria-hidden="true" />
                              ) : sorted === "desc" ? (
                                <ArrowDown className="size-4" aria-hidden="true" />
                              ) : null}
                            </span>
                          </button>
                        ) : (
                          flexRender(header.column.columnDef.header, header.getContext())
                        )}
                      </th>
                    );
                  })}
                </tr>
              ))}
            </thead>
            <tbody>
              {table.getRowModel().rows.map((row) => (
                <tr
                  key={row.id}
                  tabIndex={0}
                  onClick={() => openDocument(row.original["id"])}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      openDocument(row.original["id"]);
                    }
                  }}
                  className="cursor-pointer border-b border-border last:border-b-0 hover:bg-muted"
                >
                  {row.getVisibleCells().map((cell) => (
                    <td key={cell.id} className="px-3 py-2">
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="mt-3 flex items-center gap-2">
        <button
          type="button"
          disabled={previous.length === 0 || listQuery.isFetching}
          onClick={() => {
            const next = [...previous];
            const last = next.pop() ?? null;
            setPrevious(next);
            setCursor(last);
          }}
          className="rounded-md border border-input px-3 py-1 text-sm disabled:opacity-50"
        >
          Previous
        </button>
        <button
          type="button"
          disabled={nextCursor === null || listQuery.isFetching}
          onClick={() => {
            if (nextCursor !== null) {
              setPrevious((prev) => [...prev, cursor]);
              setCursor(nextCursor);
            }
          }}
          className="rounded-md border border-input px-3 py-1 text-sm disabled:opacity-50"
        >
          {listQuery.isFetching ? "Loading…" : "Next"}
        </button>
      </div>
    </div>
  );
}
