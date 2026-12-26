import {
  Slot,
  choiceLabel,
  fieldLabel,
  stateStyleTone,
  frontendRegistry,
  type FrontendRegistry,
  type Document,
  type EntityMeta,
  type FieldDef,
  type LayoutNode,
  type WorkflowDefinition,
} from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  Checkbox,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  ErrorBoundary,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  StatusBadge,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  type StatusTone,
} from "@justerp/ui";
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, MoreHorizontal } from "lucide-react";
import { useDeferredValue, useEffect, useMemo, useState, type JSX } from "react";
import { Link, useNavigate } from "react-router-dom";
import { reportError } from "../app/reportError.js";
import { CustomizeButton } from "../customization/CustomizeDialog.js";
import { useDocumentList, useEntityMeta, useEntityView } from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";

interface ColumnSpec {
  field: string;
  label: string;
  sortable: boolean;
  type: FieldDef["type"];
  /** The field itself, for the labels of its choices. */
  def?: FieldDef;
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
          // A tenant `view_patch` may hide list columns, like form fields (#41).
          if (child.column.hidden === true) continue;
          const def = fieldByName(meta, child.column.field);
          if (def === undefined) continue;
          specs.push({
            field: def.name,
            label: child.column.label ?? fieldLabel(def),
            sortable: def.storage !== "custom",
            type: def.type,
            def,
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
      type: field.type,
      def: field,
    }));
}

/** Generic cell text: no per-field special cases, select values stay plain. */
export function formatCellValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map((item) => formatCellValue(item)).join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  return String(value);
}

/** Cell text of a field: the labels of its choices, any other value as it is. */
export function displayValue(field: FieldDef | undefined, value: unknown): string {
  if (typeof value === "string") return choiceLabel(field, value);
  if (Array.isArray(value)) return value.map((item) => displayValue(field, item)).join(", ");
  return formatCellValue(value);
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
  subtree?: { value: string; includeSelf: boolean },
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
  // Tree entities: the filter builder offers `descendant_of`
  // on the tree's parent link, matching a subtree by ancestor name or id.
  const ancestor = (subtree?.value ?? "").trim();
  if (ancestor !== "" && meta.tree != null) {
    const leaf: Record<string, unknown> = {
      field: meta.tree.parent,
      op: "descendant_of",
      value: ancestor,
    };
    if (subtree?.includeSelf === true) leaf.include_self = true;
    conditions.push(leaf);
  }
  if (conditions.length === 0) return undefined;
  return conditions.length === 1 && conditions[0] !== undefined
    ? conditions[0]
    : { and: conditions };
}

/**
 * Presentational status tone for select cells. Keyword-based on purpose:
 * there is no tone metadata, so unrecognized values stay neutral.
 */
function toneForStatus(value: string): StatusTone {
  const normalized = value.toLowerCase();
  if (/active|paid|approved|success|complet|shipped/.test(normalized)) return "success";
  if (/pending|lead|new|trial|draft|progress/.test(normalized)) return "info";
  if (/fail|error|overdue|cancel|block|bann/.test(normalized)) return "danger";
  return "neutral";
}

/**
 * Display identifier for a row: the document's naming-series `name`
 * (e.g. `CUST-00001`), falling back to the UUID only when `name` is
 * absent (older fixtures, partial field selections).
 */
function recordName(row: Document, fallbackId: string): string {
  const name: unknown = row.name;
  return typeof name === "string" && name !== "" ? name : fallbackId;
}

function initialsOf(name: string): string {
  const words = name.split(/\s+/).filter((word) => word !== "");
  if (words.length === 0) return "–";
  const first = words[0]?.[0] ?? "";
  const second = words.length > 1 ? (words[1]?.[0] ?? "") : (words[0]?.slice(1, 2) ?? "");
  return `${first}${second}`.toUpperCase();
}

/** Small screens render cards instead of the wide table (375px friendly). */
function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(false);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const list = window.matchMedia(query);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setMatches(list.matches);
    const onChange = (event: MediaQueryListEvent): void => setMatches(event.matches);
    list.addEventListener("change", onChange);
    return () => list.removeEventListener("change", onChange);
  }, [query]);
  return matches;
}

export interface ListViewProps {
  entity: string;
  /** Registry the list toolbar slot reads (tests pass an isolated one). */
  registry?: FrontendRegistry;
}

/** Metadata-driven list: columns, filters and sort all come from metadata. */
export function ListView({ entity, registry }: ListViewProps): JSX.Element {
  const metaQuery = useEntityMeta(entity);
  const viewQuery = useEntityView(entity, "list");
  // Live updates arrive as invalidation hints and refetch through the API.
  useRealtimeInvalidation({ entities: [entity] });
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [subtreeOf, setSubtreeOf] = useState("");
  const [includeSelf, setIncludeSelf] = useState(false);
  const [sorting, setSorting] = useState<SortingState>([]);
  const deferredInputs = useDeferredValue(inputs);
  const deferredSubtreeOf = useDeferredValue(subtreeOf);
  const deferredIncludeSelf = useDeferredValue(includeSelf);
  const deferredSorting = useDeferredValue(sorting);

  const meta = metaQuery.data?.data;
  const layout = viewQuery.data?.data.layout ?? null;

  const specs = useMemo<ColumnSpec[]>(
    () => (meta === undefined ? [] : columnSpecs(meta, layout)),
    [meta, layout],
  );
  // Workflow state badge (§16): entities with an approval flow gain a
  // trailing `State` column styled by the workflow, even though
  // `workflow_state` is engine-managed and never a metadata field.
  const displaySpecs = useMemo<ColumnSpec[]>(() => {
    if (meta?.workflow == null) return specs;
    if (specs.some((spec) => spec.field === "workflow_state")) return specs;
    return [...specs, { field: "workflow_state", label: "State", sortable: false, type: "select" }];
  }, [specs, meta]);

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

  const filters = useMemo<Record<string, unknown> | undefined>(() => {
    if (meta === undefined) return undefined;
    const subtree =
      meta.tree == null
        ? undefined
        : { value: deferredSubtreeOf, includeSelf: deferredIncludeSelf };
    return buildFilters(meta, deferredInputs, subtree);
  }, [meta, deferredInputs, deferredSubtreeOf, deferredIncludeSelf]);

  // NB: on query error `data` stays `undefined`, so the error branch must
  // come first — otherwise a 403 hangs on "Loading…" instead of rendering.
  if (metaQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load {entity}.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(metaQuery.error)}</p>
        <Button type="button" variant="outline" onClick={() => void metaQuery.refetch()}>
          Retry
        </Button>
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
      {/* Wrapping header: the buttons flex-wrap so the toolbar stays
          reachable on a 375px viewport. List actions arrive through
          `{entity}.list.toolbar`: contributing modules render there,
          and an empty slot renders nothing. */}
      <div className="mb-1 flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h1 className="break-words text-2xl font-semibold tracking-tight">{meta.label}</h1>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <ErrorBoundary
            name="list-toolbar"
            onError={(error) =>
              reportError(error, {
                route: window.location.pathname,
                entity,
                boundary: "list-toolbar",
              })
            }
          >
            <Slot
              name={`${entity}.list.toolbar`}
              registry={registry ?? frontendRegistry}
              entity={entity}
              entityLabel={meta.label}
              columns={specs.map((spec) => ({ name: spec.field, label: spec.label }))}
              filters={filters}
              orderBy={orderBy}
            />
          </ErrorBoundary>
          <ErrorBoundary
            name="customize-dialog"
            onError={(error) =>
              reportError(error, {
                route: window.location.pathname,
                entity,
                boundary: "customize-dialog",
              })
            }
          >
            <CustomizeButton entity={entity} entityLabel={meta.label} />
          </ErrorBoundary>
          <NewButton entity={entity} />
        </div>
      </div>
      {filterFields.length > 0 && (
        <form
          aria-label="Filters"
          className="mb-3 flex flex-wrap items-end gap-2"
          onSubmit={(event) => event.preventDefault()}
        >
          {filterFields.map((field) =>
            field.type === "select" ? (
              <div key={field.name} className="flex w-80 max-w-full flex-col gap-1.5">
                <Label htmlFor={`filter-${field.name}`}>{fieldLabel(field)}</Label>
                <Select
                  value={inputs[field.name] ?? "__all"}
                  onValueChange={(value) => {
                    const next = value === "__all" ? "" : value;
                    setInputs((prev) => ({ ...prev, [field.name]: next }));
                  }}
                >
                  <SelectTrigger id={`filter-${field.name}`}>
                    <SelectValue placeholder="All" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="__all">All</SelectItem>
                    {choiceOptions(field).map((choice) => (
                      <SelectItem key={choice.value} value={choice.value}>
                        {choice.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ) : (
              <div key={field.name} className="flex w-80 max-w-full flex-col gap-1.5">
                <Label htmlFor={`filter-${field.name}`}>{fieldLabel(field)}</Label>
                <Input
                  id={`filter-${field.name}`}
                  type="search"
                  value={inputs[field.name] ?? ""}
                  placeholder={`Search ${fieldLabel(field)}`}
                  onChange={(event) => {
                    const value = event.target.value;
                    setInputs((prev) => ({ ...prev, [field.name]: value }));
                  }}
                />
              </div>
            ),
          )}
          {meta.tree != null && (
            <div className="flex w-80 max-w-full flex-col gap-1.5">
              <Label htmlFor="filter-subtree">Descendant of</Label>
              <Input
                id="filter-subtree"
                type="search"
                value={subtreeOf}
                placeholder="Ancestor name or ID"
                onChange={(event) => setSubtreeOf(event.target.value)}
              />
              <label
                htmlFor="filter-subtree-self"
                className="flex items-center gap-2 text-sm text-muted-foreground"
              >
                <Checkbox
                  id="filter-subtree-self"
                  checked={includeSelf}
                  onCheckedChange={(checked) => setIncludeSelf(checked === true)}
                />
                Include the ancestor itself
              </label>
            </div>
          )}
        </form>
      )}
      <ListTable
        key={`${entity}:${resetKey}`}
        entity={entity}
        entityLabel={meta.label}
        specs={displaySpecs}
        workflow={meta.workflow ?? null}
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
    <Button type="button" onClick={() => void navigate(`/app/${entity}/new`)}>
      New
    </Button>
  );
}

interface ListTableProps {
  entity: string;
  /** Entity label for the empty state ("No Customer records found."). */
  entityLabel: string;
  specs: ColumnSpec[];
  /** Effective workflow for the state badge, null when none (§16). */
  workflow: WorkflowDefinition | null;
  filters: Record<string, unknown> | undefined;
  orderBy: string | undefined;
  sorting: SortingState;
  onSortingChange: (sorting: SortingState) => void;
}

function ListTable({
  entity,
  entityLabel,
  specs,
  workflow,
  filters,
  orderBy,
  sorting,
  onSortingChange,
}: ListTableProps): JSX.Element {
  const navigate = useNavigate();
  const [cursor, setCursor] = useState<string | null>(null);
  const [previous, setPrevious] = useState<(string | null)[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const isMobile = useMediaQuery("(max-width: 767px)");

  const listQuery = useDocumentList(entity, { filters, orderBy, limit: 20, cursor });

  const columns = useMemo<ColumnDef<Document>[]>(
    () =>
      specs.map((spec) => ({
        id: spec.field,
        header: spec.label,
        accessorFn: (row) => row[spec.field],
        cell: (info) => {
          const value = info.getValue();
          if (spec.field === "workflow_state" && typeof value === "string" && workflow !== null) {
            const style = workflow.states.find((state) => state.name === value)?.style;
            return <StatusBadge tone={stateStyleTone(style)}>{value}</StatusBadge>;
          }
          if (spec.type === "select" && typeof value === "string") {
            return (
              <StatusBadge tone={toneForStatus(value)}>{choiceLabel(spec.def, value)}</StatusBadge>
            );
          }
          return displayValue(spec.def, value);
        },
        enableSorting: spec.sortable,
      })),
    [specs, workflow],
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
      void navigate(`/app/${entity}/${encodeURIComponent(id)}`);
    }
  }

  function toggleRow(id: string, checked: boolean): void {
    setSelected((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  if (listQuery.isPending) {
    return (
      <Card>
        <CardContent className="flex flex-col gap-2 p-4" role="status">
          <span className="sr-only">Loading records…</span>
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-[52px] w-full" />
          <Skeleton className="h-[52px] w-full" />
          <Skeleton className="h-[52px] w-full" />
        </CardContent>
      </Card>
    );
  }
  if (listQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load records.</p>
        <p className="text-sm text-muted-foreground">{queryErrorMessage(listQuery.error)}</p>
        <Button type="button" variant="outline" onClick={() => void listQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }

  const items = listQuery.data.items;
  const nextCursor = listQuery.data.next_cursor;
  const rows = table.getRowModel().rows;
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  const rowIds = rows.map((row) => String(row.original.id ?? row.id));
  const selectedCount = rowIds.filter((id) => selected.has(id)).length;
  const allSelected = rowIds.length > 0 && selectedCount === rowIds.length;

  if (items.length === 0) {
    return (
      <Card>
        <CardContent className="flex flex-col items-start gap-2 py-6">
          <p role="status" className="text-sm text-muted-foreground">
            No {entityLabel} records found.
          </p>
          <NewButton entity={entity} />
        </CardContent>
      </Card>
    );
  }

  const statusSpec = specs.find((spec) => spec.type === "select");
  const [titleSpec, ...restSpecs] = specs;
  const detailSpec = restSpecs.find(
    (spec) => spec !== statusSpec && typeof items[0]?.[spec.field] === "string",
  );
  const workflowToneFor = (value: string): StatusTone => {
    if (workflow === null) return toneForStatus(value);
    const style = workflow.states.find((state) => state.name === value)?.style;
    return stateStyleTone(style);
  };

  return (
    <div>
      <Tabs defaultValue="all">
        <TabsList aria-label="Saved views">
          <TabsTrigger value="all">
            All
            <Badge variant="secondary" className="ml-1.5">
              {items.length}
            </Badge>
          </TabsTrigger>
        </TabsList>
        <TabsContent value="all">
          {isMobile ? (
            <ul className="mt-3 flex flex-col gap-3" aria-label={`${entityLabel} records`}>
              {rows.map((row) => {
                // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
                const id = String(row.original.id ?? row.id);
                const title =
                  titleSpec === undefined ? id : formatCellValue(row.original[titleSpec.field]);
                const status = statusSpec === undefined ? null : row.original[statusSpec.field];
                const detail = detailSpec === undefined ? null : row.original[detailSpec.field];
                return (
                  <li key={row.id}>
                    <Link
                      to={`/app/${entity}/${encodeURIComponent(id)}`}
                      className="flex items-center gap-3 rounded-lg border border-border bg-card p-4 shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
                    >
                      <span
                        aria-hidden="true"
                        className="flex size-10 shrink-0 items-center justify-center rounded-full bg-primary text-sm font-semibold text-primary-foreground"
                      >
                        {initialsOf(title)}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-medium">{title}</span>
                        {typeof detail === "string" && detail !== "" && (
                          <span className="block truncate text-sm text-muted-foreground">
                            {choiceLabel(detailSpec?.def, detail)}
                          </span>
                        )}
                      </span>
                      {typeof status === "string" && (
                        <StatusBadge
                          tone={
                            statusSpec?.field === "workflow_state"
                              ? workflowToneFor(status)
                              : toneForStatus(status)
                          }
                        >
                          {choiceLabel(statusSpec?.def, status)}
                        </StatusBadge>
                      )}
                    </Link>
                  </li>
                );
              })}
            </ul>
          ) : (
            <Card className="mt-3">
              <CardContent className="p-0">
                <Table>
                  <TableHeader>
                    {table.getHeaderGroups().map((group) => (
                      <TableRow key={group.id} className="hover:bg-transparent">
                        <TableHead className="h-10 w-10 border-b-2 border-border-strong bg-muted">
                          <Checkbox
                            checked={
                              allSelected ? true : selectedCount > 0 ? "indeterminate" : false
                            }
                            onCheckedChange={(checked) => {
                              setSelected(() => (checked === true ? new Set(rowIds) : new Set()));
                            }}
                            aria-label="Select all rows"
                          />
                        </TableHead>
                        {group.headers.map((header) => {
                          const sorted = header.column.getIsSorted();
                          return (
                            <TableHead
                              key={header.id}
                              scope="col"
                              aria-sort={
                                sorted === false
                                  ? undefined
                                  : sorted === "asc"
                                    ? "ascending"
                                    : "descending"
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
                          <span className="sr-only">Row actions</span>
                        </TableHead>
                      </TableRow>
                    ))}
                  </TableHeader>
                  <TableBody>
                    {rows.map((row, rowIndex) => {
                      const id = rowIds[rowIndex] ?? row.id;
                      const title =
                        titleSpec === undefined
                          ? id
                          : formatCellValue(row.original[titleSpec.field]);
                      return (
                        <TableRow
                          key={row.id}
                          data-state={selected.has(id) ? "selected" : undefined}
                          tabIndex={0}
                          onClick={() => openDocument(row.original.id)}
                          onKeyDown={(event) => {
                            if (event.key === "Enter" || event.key === " ") {
                              event.preventDefault();
                              openDocument(row.original.id);
                            }
                          }}
                          className="h-[52px] cursor-pointer data-[state=selected]:bg-primary-soft"
                        >
                          <TableCell onClick={(event) => event.stopPropagation()}>
                            <Checkbox
                              checked={selected.has(id)}
                              onCheckedChange={(checked) => toggleRow(id, checked === true)}
                              aria-label={`Select row ${title}`}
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
                                  aria-label={`Row actions for ${title}`}
                                  className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                >
                                  <MoreHorizontal className="size-4" aria-hidden="true" />
                                </button>
                              </DropdownMenuTrigger>
                              <DropdownMenuContent align="end">
                                <DropdownMenuItem onSelect={() => openDocument(row.original.id)}>
                                  Open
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
          )}
          {selectedCount > 0 && (
            <div
              role="status"
              className="fixed bottom-4 left-1/2 z-40 flex max-w-[calc(100vw-2rem)] -translate-x-1/2 items-center gap-3 rounded-xl bg-foreground px-4 py-2 text-sm text-card shadow-lg"
            >
              <span>{selectedCount} selected</span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setSelected(new Set())}
                className="text-card hover:bg-accent hover:text-accent-foreground"
              >
                Clear
              </Button>
            </div>
          )}
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
            <p role="status" className="text-sm text-muted-foreground">
              Showing {items.length} records
            </p>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                disabled={previous.length === 0 || listQuery.isFetching}
                onClick={() => {
                  const next = [...previous];
                  const last = next.pop() ?? null;
                  setPrevious(next);
                  setCursor(last);
                }}
              >
                Previous
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={nextCursor === null || listQuery.isFetching}
                onClick={() => {
                  if (nextCursor !== null) {
                    setPrevious((prev) => [...prev, cursor]);
                    setCursor(nextCursor);
                  }
                }}
              >
                {listQuery.isFetching ? "Loading…" : "Next"}
              </Button>
            </div>
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}
