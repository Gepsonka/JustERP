import {
  Slot,
  choiceList,
  dateOfDay,
  dayOfDate,
  fieldLabel,
  startOfLocalDay,
  useI18n,
  useTimeZone,
  workflowStateField,
  frontendRegistry,
  type FrontendRegistry,
  type EntityMeta,
  type LayoutNode,
  type WorkflowDefinition,
} from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  Checkbox,
  ErrorBoundary,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  useIsCompact,
} from "@justerp/ui";
import type { SortingState } from "@tanstack/react-table";
import { ListFilter } from "lucide-react";
import { useDeferredValue, useMemo, useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { reportError } from "../app/reportError.js";
import { CustomizeButton } from "../customization/CustomizeDialog.js";
import { useDocumentList, useEntityMeta, useEntityView } from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";
import { columnSpecs, type ColumnSpec } from "./listColumns.js";
import { ListPager, SelectionBar } from "./ListPager.js";
import { ListSortControl } from "./ListSortControl.js";
import { RecordCards } from "./RecordCards.js";
import { RecordTable } from "./RecordTable.js";

/** Surface the server message (notably 403 titles) in the error path. */
function queryErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unknown error";
}

const RECORD_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

/** The server refuses a part of an id, so an id filters only once it is complete. */
function isPartialId(field: EntityMeta["fields"][number], value: string): boolean {
  return field.holds_id === true && value !== "" && !RECORD_ID.test(value);
}

/** Dates are filtered by a whole day, which for a point in time is the person's. */
const isDated = (field: EntityMeta["fields"][number]): boolean =>
  field.type === "date" || field.type === "datetime";

function dayFilter(field: EntityMeta["fields"][number], day: string): Record<string, unknown>[] {
  const date = dateOfDay(day);
  if (date === null) return [];
  if (field.type === "date") return [{ field: field.name, op: "=", value: day }];
  return [
    { field: field.name, op: ">=", value: startOfLocalDay(day) },
    { field: field.name, op: "<", value: startOfLocalDay(dayOfDate(date, 1)) },
  ];
}

/** Quick filters (`in_filter`): selects, ids and days match exactly, everything else contains. */
function buildFilters(
  meta: EntityMeta,
  inputs: Record<string, string>,
  subtree?: { value: string; includeSelf: boolean },
): Record<string, unknown> | undefined {
  const conditions: Record<string, unknown>[] = [];
  for (const field of meta.fields) {
    if (field.in_filter !== true) continue;
    const raw = (inputs[field.name] ?? "").trim();
    if (raw === "" || isPartialId(field, raw)) continue;
    if (field.type === "select" || field.holds_id === true) {
      conditions.push({ field: field.name, op: "=", value: raw });
    } else if (isDated(field)) {
      conditions.push(...dayFilter(field, raw));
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

export interface ListViewProps {
  entity: string;
  /** Registry the slots of the list read (tests pass an isolated one). */
  registry?: FrontendRegistry;
}

/** Metadata-driven list: columns, filters and sort all come from metadata. */
export function ListView({ entity, registry }: ListViewProps): JSX.Element {
  const { t } = useI18n();
  const compact = useIsCompact();
  const zone = useTimeZone();
  const [filtersOpen, setFiltersOpen] = useState(false);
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
    const def = workflowStateField(meta.workflow, t("workflow.state_label"));
    const label = fieldLabel(def);
    return [...specs, { field: def.name, label, sortable: false, type: def.type, def }];
  }, [specs, meta, t]);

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
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `startOfLocalDay` reads the zone itself
  }, [meta, deferredInputs, deferredSubtreeOf, deferredIncludeSelf, zone]);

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
  // Phones keep one search box in view and fold the other filters away.
  const mainFilter =
    filterFields.find((field) => field.type !== "select" && !isDated(field)) ?? filterFields[0];
  const foldedFilters = filterFields.filter((field) => field !== mainFilter);
  const canFold = compact && (foldedFilters.length > 0 || meta.tree != null);
  const foldNow = canFold && !filtersOpen;
  const visibleFilters = foldNow
    ? filterFields.filter((field) => field === mainFilter)
    : filterFields;
  const activeFolded =
    foldedFilters.filter((field) => {
      const value = (inputs[field.name] ?? "").trim();
      return value !== "" && !isPartialId(field, value);
    }).length + (subtreeOf.trim() === "" ? 0 : 1);
  const resetKey = JSON.stringify({ f: filters ?? null, o: orderBy ?? null });

  return (
    <section aria-label={meta.label}>
      {/* Wrapping header: the buttons flex-wrap so the toolbar stays
          reachable on a 375px viewport. List actions arrive through
          `{entity}.list.toolbar`: contributing modules render there,
          and an empty slot renders nothing. */}
      <div className="mb-1 flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          {/* The phone title bar shows the name already. */}
          <h1 className="break-words text-2xl font-semibold tracking-tight max-md:sr-only">
            {meta.label}
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2 max-md:w-full md:shrink-0">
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
              canImport={meta.caller_rights?.import ?? true}
              canExport={meta.caller_rights?.export ?? false}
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
          {/* Phones have "+" in the title bar instead. */}
          <NewButton entity={entity} className="max-md:hidden" />
        </div>
      </div>
      {filterFields.length > 0 && (
        <form
          aria-label="Filters"
          className="mb-3 flex flex-wrap items-end gap-2"
          onSubmit={(event) => event.preventDefault()}
        >
          {visibleFilters.map((field) => {
            const partialId = isPartialId(field, (inputs[field.name] ?? "").trim());
            const hintId = `filter-${field.name}-hint`;
            return field.type === "select" ? (
              <div key={field.name} className="flex w-80 max-w-full flex-col gap-1.5 max-md:w-full">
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
                    {choiceList(field).map((choice) => (
                      <SelectItem key={choice.value} value={choice.value}>
                        {choice.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ) : (
              <div key={field.name} className="flex w-80 max-w-full flex-col gap-1.5 max-md:w-full">
                <Label htmlFor={`filter-${field.name}`}>{fieldLabel(field)}</Label>
                <Input
                  id={`filter-${field.name}`}
                  type={isDated(field) ? "date" : "search"}
                  value={inputs[field.name] ?? ""}
                  placeholder={`Search ${fieldLabel(field)}`}
                  aria-describedby={partialId ? hintId : undefined}
                  onChange={(event) => {
                    const value = event.target.value;
                    setInputs((prev) => ({ ...prev, [field.name]: value }));
                  }}
                />
                {partialId && (
                  <p id={hintId} className="text-sm text-muted-foreground">
                    {t("list.filter_whole_id")}
                  </p>
                )}
              </div>
            );
          })}
          {meta.tree != null && !foldNow && (
            <div className="flex w-80 max-w-full flex-col gap-1.5 max-md:w-full">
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
      {compact && (
        <div className="mb-3 flex gap-2">
          {canFold && (
            <Button
              type="button"
              variant="outline"
              aria-expanded={filtersOpen}
              onClick={() => setFiltersOpen((open) => !open)}
            >
              <ListFilter aria-hidden="true" />
              {activeFolded > 0
                ? t("list.filters_active", { count: activeFolded })
                : t("list.filters")}
            </Button>
          )}
          <ListSortControl specs={displaySpecs} sorting={sorting} onSortingChange={setSorting} />
        </div>
      )}
      <ListTable
        key={`${entity}:${resetKey}`}
        entity={entity}
        registry={registry ?? frontendRegistry}
        meta={meta}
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

function NewButton({ entity, className }: { entity: string; className?: string }): JSX.Element {
  const navigate = useNavigate();
  return (
    <Button type="button" className={className} onClick={() => void navigate(`/app/${entity}/new`)}>
      New
    </Button>
  );
}

interface ListTableProps {
  entity: string;
  registry: FrontendRegistry;
  meta: EntityMeta;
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
  registry,
  meta,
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
  const compact = useIsCompact();

  const listQuery = useDocumentList(entity, { filters, orderBy, limit: 20, cursor });

  function openDocument(id: string): void {
    void navigate(`/app/${entity}/${encodeURIComponent(id)}`);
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
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  const records = items.map((record, index) => ({ id: String(record.id ?? index), record }));
  const selectedCount = records.filter(({ id }) => selected.has(id)).length;
  function selectAll(checked: boolean): void {
    setSelected(new Set(checked ? records.map(({ id }) => id) : []));
  }

  if (items.length === 0) {
    return (
      <Card>
        <CardContent className="flex flex-col items-start gap-2 py-6">
          <p role="status" className="text-sm text-muted-foreground">
            No {meta.label} records found.
          </p>
          <NewButton entity={entity} />
        </CardContent>
      </Card>
    );
  }

  const page = (
    <>
      {compact ? (
        <RecordCards
          entity={entity}
          meta={meta}
          specs={specs}
          workflow={workflow}
          records={records}
          selected={selected}
          onSelect={toggleRow}
          onSelectAll={selectAll}
        />
      ) : (
        <RecordTable
          specs={specs}
          workflow={workflow}
          records={records}
          sorting={sorting}
          onSortingChange={onSortingChange}
          selected={selected}
          onSelect={toggleRow}
          onSelectAll={selectAll}
          onOpen={openDocument}
        />
      )}
      {selectedCount > 0 && (
        <SelectionBar count={selectedCount} onClear={() => setSelected(new Set())}>
          <ErrorBoundary
            name="list-row-actions"
            onError={(error) =>
              reportError(error, {
                route: window.location.pathname,
                entity,
                boundary: "list-row-actions",
              })
            }
          >
            <Slot
              name={`${entity}.list.row_actions`}
              registry={registry}
              entity={entity}
              documentIds={records.filter(({ id }) => selected.has(id)).map(({ id }) => id)}
            />
          </ErrorBoundary>
        </SelectionBar>
      )}
      <ListPager
        count={items.length}
        busy={listQuery.isFetching}
        // Room to scroll the paging buttons clear of the selection bar.
        className={selectedCount > 0 ? "max-md:pb-16" : undefined}
        onPrevious={
          previous.length === 0
            ? undefined
            : () => {
                setCursor(previous.at(-1) ?? null);
                setPrevious(previous.slice(0, -1));
              }
        }
        onNext={
          nextCursor === null
            ? undefined
            : () => {
                setPrevious([...previous, cursor]);
                setCursor(nextCursor);
              }
        }
      />
    </>
  );
  // One saved view is not worth a tab row above the cards.
  if (compact) return page;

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
        <TabsContent value="all">{page}</TabsContent>
      </Tabs>
    </div>
  );
}
