import {
  ApiError,
  choiceLabel,
  isAnswerMissing,
  isRetryableConflict,
  RepeatSafeUpdate,
  resourceKeys,
  useI18n,
  useUiStore,
  type Document,
  type EntityMeta,
  type FieldDef,
  type KanbanConfig,
} from "@justerp/engine";
import {
  Button,
  Card,
  CardContent,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  Skeleton,
  StatusBadge,
} from "@justerp/ui";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { MoreHorizontal } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type JSX } from "react";
import { Link, useNavigate } from "react-router-dom";
import { getApi } from "../app/api.js";
import { CustomizeButton } from "../customization/CustomizeDialog.js";
import { useDocumentList, useEntityMeta, useEntityView } from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";
import {
  DEFAULT_CARD_LIMIT,
  UNASSIGNED_COLUMN,
  buildMovePayload,
  cardTitle,
  columnKeyOf,
  groupFieldOf,
  orderColumns,
  parseKanbanConfig,
} from "./kanban.js";
import { displayValue } from "./listColumns.js";
import { useTitledRecords } from "./useTitledRecords.js";

/** Status tone mirrors the list's select cells (keyword-based, neutral fallback). */
function toneForValue(value: string): "success" | "info" | "danger" | "neutral" {
  const normalized = value.toLowerCase();
  if (/active|paid|approved|success|complet|shipped/.test(normalized)) return "success";
  if (/pending|lead|new|trial|draft|progress/.test(normalized)) return "info";
  if (/fail|error|overdue|cancel|block|bann/.test(normalized)) return "danger";
  return "neutral";
}

/** A field by name, for the labels of its choices. */
function fieldOf(meta: EntityMeta, name: string): FieldDef | undefined {
  return meta.fields.find((field) => field.name === name);
}

function columnFilters(groupBy: string, column: string): Record<string, unknown> {
  if (column === UNASSIGNED_COLUMN) return { field: groupBy, op: "is_null" };
  return { field: groupBy, op: "=", value: column };
}

export interface KanbanViewProps {
  entity: string;
}

type CardMoves = RepeatSafeUpdate<Record<string, unknown>, Document>;

interface DraggingCard {
  id: string;
  record: Document;
}

/**
 * Metadata-driven kanban board (issue #56): one filtered, keyset-paged
 * request per column, HTML5 drag-and-drop plus a "Move to" menu on every
 * card, optimistic moves through the normal PATCH with the document
 * version (409 shows the conflict banner like the form).
 */
export function KanbanView({ entity }: KanbanViewProps): JSX.Element {
  const { t } = useI18n();
  const metaQuery = useEntityMeta(entity);
  const viewQuery = useEntityView(entity, "kanban");
  useRealtimeInvalidation({ entities: [entity] });
  const queryClient = useQueryClient();
  const pushToast = useUiStore((state) => state.pushToast);
  const [conflict, setConflict] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const [pendingMoves, setPendingMoves] = useState<Record<string, string>>({});
  const [dragging, setDragging] = useState<DraggingCard | null>(null);
  const movesByCard = useRef(new Map<string, CardMoves>());

  const meta = metaQuery.data?.data;
  const config = useMemo<KanbanConfig | null>(
    () => parseKanbanConfig(viewQuery.data?.data.layout ?? null),
    [viewQuery.data],
  );
  const groupField = useMemo(() => groupFieldOf(meta, config?.group_by), [meta, config]);
  const readOnly = groupField?.read_only === true;

  // Columns come from the layout order plus the field choices — no extra
  // round-trip. Values outside the choices (stale data, widened
  // vocabularies) cannot be enumerated up front, so each column also
  // reports strays it sees; the Unassigned catch-all is always present.
  const [strays, setStrays] = useState<string[]>([]);
  const columns = useMemo(() => {
    if (config === null || groupField === undefined) return [];
    return orderColumns(config, groupField, strays);
  }, [config, groupField, strays]);

  /** Moves of one card, which know their own move when its answer got lost. */
  function movesOf(id: string): CardMoves {
    const moves =
      movesByCard.current.get(id) ??
      new RepeatSafeUpdate(
        (values, version, idempotencyKey) =>
          getApi().updateDocument(entity, id, { ...values, version }, { idempotencyKey }),
        () => getApi().getDocument(entity, id),
      );
    movesByCard.current.set(id, moves);
    return moves;
  }

  const moveMutation = useMutation({
    mutationFn: ({ id, target, version }: { id: string; target: string; version: number }) => {
      const value = target === UNASSIGNED_COLUMN ? null : target;
      return movesOf(id).run({ [config?.group_by ?? ""]: value }, version);
    },
    onSuccess: (_data, input) => {
      setPendingMoves((prev) => {
        const next = { ...prev };
        // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
        delete next[input.id];
        return next;
      });
      void queryClient.invalidateQueries({ queryKey: resourceKeys.entity(entity) });
    },
    onError: (error, input) => {
      setPendingMoves((prev) => {
        const next = { ...prev };
        // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
        delete next[input.id];
        return next;
      });
      if (error instanceof ApiError && error.status === 409 && !isRetryableConflict(error)) {
        setConflict(true);
        setAnnouncement("This record was changed by someone else. Reload to see their version.");
      } else if (error instanceof ApiError && error.status === 403) {
        pushToast({ title: "You don't have permission to move this card.", variant: "error" });
        setAnnouncement("Move failed: no permission.");
      } else if (isAnswerMissing(error)) {
        pushToast({ title: t("write.move_unanswered"), variant: "error", stays: true });
        setAnnouncement(t("write.move_unanswered"));
      } else {
        pushToast({ title: "Move failed — the card is back where it was.", variant: "error" });
        setAnnouncement("Move failed — the card is back where it was.");
      }
      void queryClient.invalidateQueries({ queryKey: resourceKeys.entity(entity) });
    },
  });

  function moveCard(record: Document, target: string): void {
    if (config === null || meta === undefined) return;
    const id = typeof record.id === "string" ? record.id : null;
    if (id === null) return;
    if (columnKeyOf(record, config.group_by) === target || readOnly || moveMutation.isPending) {
      return;
    }
    const payload = buildMovePayload(record, config.group_by, target);
    if (payload === null) {
      pushToast({ title: "Move failed — reload and try again.", variant: "error" });
      return;
    }
    const title = cardTitle(record, meta, config);
    setConflict(false);
    setPendingMoves((prev) => ({ ...prev, [id]: target }));
    setAnnouncement(`Moving ${title} to ${target}.`);
    moveMutation.mutate(
      { id, target, version: payload.version },
      { onSuccess: () => setAnnouncement(`Moved ${title} to ${target}.`) },
    );
  }

  if (metaQuery.isError || viewQuery.isError) {
    const error = metaQuery.isError ? metaQuery.error : viewQuery.error;
    return (
      <div role="alert">
        <p>Could not load {entity}.</p>
        <p className="text-sm text-muted-foreground">
          {error instanceof Error ? error.message : "Unknown error"}
        </p>
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            void metaQuery.refetch();
            void viewQuery.refetch();
          }}
        >
          Retry
        </Button>
      </div>
    );
  }
  if (meta === undefined || config === null || groupField === undefined) {
    if (viewQuery.data !== undefined) {
      return (
        <div role="alert">
          <p>The Kanban view for {entity} is not configured correctly.</p>
          <p className="text-sm text-muted-foreground">
            The layout needs a `kanban` element with a `group_by` field from the entity.
          </p>
        </div>
      );
    }
    return <p role="status">Loading…</p>;
  }

  const allColumns = columns.map((column) => column.key);

  return (
    <section aria-label={`${meta.label} board`}>
      <BoardHeader entity={entity} label={meta.label} />
      {conflict && (
        <div role="alert" className="mb-3 rounded-lg border border-destructive bg-card p-4">
          <p className="text-sm font-medium">This record was changed by someone else.</p>
          <p className="text-sm text-muted-foreground">
            Reload to see their version, then move the card again.
          </p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="mt-2"
            onClick={() => {
              setConflict(false);
              void queryClient.invalidateQueries({ queryKey: resourceKeys.entity(entity) });
            }}
          >
            Reload
          </Button>
        </div>
      )}
      <div role="status" aria-live="polite" className="sr-only">
        {announcement}
      </div>
      {/* Horizontal scroll with column snap keeps 375px usable. */}
      <div className="flex snap-x snap-mandatory gap-3 overflow-x-auto pb-2">
        {columns.map((column) => (
          <BoardColumn
            key={column.key}
            entity={entity}
            meta={meta}
            config={config}
            columnKey={column.key}
            readOnly={readOnly}
            pendingMoves={pendingMoves}
            dragging={dragging}
            setDragging={setDragging}
            onMove={moveCard}
            allColumns={allColumns}
            reportStray={(value) => {
              setStrays((prev) => (prev.includes(value) ? prev : [...prev, value]));
            }}
          />
        ))}
      </div>
    </section>
  );
}

function BoardHeader({ entity, label }: { entity: string; label: string }): JSX.Element {
  const navigate = useNavigate();
  return (
    <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
      <h1 className="break-words text-2xl font-semibold tracking-tight max-md:sr-only">{label}</h1>
      <div className="flex flex-wrap items-center gap-2 md:shrink-0">
        <CustomizeButton entity={entity} entityLabel={label} />
        <Button
          type="button"
          onClick={() => void navigate(`/app/${entity}/new`)}
          // Phones have "+" in the title bar instead.
          className="max-md:hidden"
        >
          New
        </Button>
      </div>
    </div>
  );
}

interface ColumnProps {
  entity: string;
  meta: EntityMeta;
  config: KanbanConfig;
  columnKey: string;
  readOnly: boolean;
  pendingMoves: Record<string, string>;
  dragging: DraggingCard | null;
  setDragging: (dragging: DraggingCard | null) => void;
  onMove: (record: Document, target: string) => void;
  allColumns: string[];
  reportStray: (value: string) => void;
}

/** One board column: its own filtered, keyset-paged request plus Load more. */
function BoardColumn({
  entity,
  meta,
  config,
  columnKey,
  readOnly,
  pendingMoves,
  dragging,
  setDragging,
  onMove,
  allColumns,
  reportStray,
}: ColumnProps): JSX.Element | null {
  const limit = config.card_limit ?? DEFAULT_CARD_LIMIT;
  const [cursor, setCursor] = useState<string | null>(null);
  const [previousPages, setPreviousPages] = useState<Document[][]>([]);

  const filters = useMemo(
    () => columnFilters(config.group_by, columnKey),
    [config.group_by, columnKey],
  );
  const listQuery = useDocumentList(entity, { filters, limit, cursor });

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setCursor(null);
    setPreviousPages([]);
  }, [columnKey, limit, config.group_by]);

  const loaded = listQuery.data !== undefined;
  const page = useMemo(() => listQuery.data?.items ?? [], [listQuery.data]);
  const stored = useMemo(() => [...previousPages.flat(), ...page], [previousPages, page]);
  const fields = useMemo(() => cardFieldsOf(meta, config), [meta, config]);
  const items = useTitledRecords(fields, stored);
  const nextCursor = listQuery.data?.next_cursor ?? null;

  // Stray values (outside the field choices) surface as their own columns.
  useEffect(() => {
    for (const record of page) {
      const value = record[config.group_by];
      if (typeof value === "string" && value !== "" && value !== columnKey) {
        reportStray(value);
      }
    }
  }, [page, config.group_by, columnKey, reportStray]);

  // `show_empty: false` hides configured columns that load with no cards.
  if (config.show_empty === false && loaded && items.length === 0) return null;

  const dropTarget =
    dragging === null
      ? {}
      : {
          onDragOver: (event: React.DragEvent): void => {
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
          },
          onDrop: (event: React.DragEvent): void => {
            event.preventDefault();
            const current = dragging;
            setDragging(null);
            // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
            if (current !== null) onMove(current.record, columnKey);
          },
        };

  const columnLabel = choiceLabel(fieldOf(meta, config.group_by), columnKey);

  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- drag-and-drop drop zone; the handlers only accept drops
    <section
      aria-label={`${columnLabel}, ${items.length} cards`}
      onDragOver={dropTarget.onDragOver}
      onDrop={dropTarget.onDrop}
      className="w-70 shrink-0 snap-start rounded-xl border border-border bg-muted/40 p-2"
    >
      <header className="flex items-center justify-between px-1 py-1.5">
        <h2 className="truncate text-sm font-semibold">{columnLabel}</h2>
        <span
          aria-label={`${items.length} cards in ${columnLabel}`}
          className="rounded-full bg-muted px-2 py-0.5 text-xs tabular-nums text-muted-foreground"
        >
          {loaded ? items.length : "…"}
        </span>
      </header>
      {listQuery.isPending && previousPages.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col gap-2 p-3" role="status">
            <span className="sr-only">Loading {columnLabel}…</span>
            <Skeleton className="h-16 w-full" />
            <Skeleton className="h-16 w-full" />
          </CardContent>
        </Card>
      ) : listQuery.isError ? (
        <div role="alert" className="rounded-lg border border-border bg-card p-3 text-sm">
          <p>Could not load this column.</p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="mt-2"
            onClick={() => void listQuery.refetch()}
          >
            Retry
          </Button>
        </div>
      ) : (
        <>
          <ol aria-label={`${columnLabel} cards`} className="flex flex-col gap-2">
            {items.map((record) => (
              <BoardCard
                key={String(record.id)}
                entity={entity}
                meta={meta}
                config={config}
                record={record}
                renderedColumn={columnKey}
                readOnly={readOnly}
                pendingMoves={pendingMoves}
                setDragging={setDragging}
                onMove={onMove}
                allColumns={allColumns}
              />
            ))}
          </ol>
          {items.length === 0 && (
            <p className="rounded-lg border border-dashed border-border p-3 text-center text-sm text-muted-foreground">
              {readOnly ? "No cards." : "No cards. Drag one here."}
            </p>
          )}
          {nextCursor !== null && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="mt-2 w-full"
              disabled={listQuery.isFetching}
              onClick={() => {
                setPreviousPages((prev) => [...prev, page]);
                setCursor(nextCursor);
              }}
            >
              {listQuery.isFetching ? "Loading…" : "Load more"}
            </Button>
          )}
        </>
      )}
    </section>
  );
}

/** The fields a card shows. */
function cardFieldsOf(meta: EntityMeta, config: KanbanConfig): FieldDef[] {
  const names = [
    config.title_field,
    meta.title_field,
    ...(config.card_fields ?? []),
    ...(config.badge_fields ?? []),
  ];
  return meta.fields.filter((field) => names.includes(field.name));
}

interface CardProps {
  entity: string;
  meta: EntityMeta;
  config: KanbanConfig;
  record: Document;
  renderedColumn: string;
  readOnly: boolean;
  pendingMoves: Record<string, string>;
  setDragging: (dragging: DraggingCard | null) => void;
  onMove: (record: Document, target: string) => void;
  allColumns: string[];
}

function BoardCard({
  entity,
  meta,
  config,
  record,
  renderedColumn,
  readOnly,
  pendingMoves,
  setDragging,
  onMove,
  allColumns,
}: CardProps): JSX.Element {
  const { language } = useI18n();
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  const id = String(record.id ?? "");
  const optimisticColumn = pendingMoves[id];
  const title = cardTitle(record, meta, config);
  const cardFields = config.card_fields ?? [];
  const badgeFields = config.badge_fields ?? [];
  const groupField = fieldOf(meta, config.group_by);

  return (
    <li>
      <Card
        data-testid={`kanban-card-${id}`}
        draggable={!readOnly && optimisticColumn === undefined}
        onDragStart={(event) => {
          event.dataTransfer.setData("text/plain", id);
          event.dataTransfer.effectAllowed = "move";
          setDragging({ id, record });
        }}
        onDragEnd={() => setDragging(null)}
        className={optimisticColumn !== undefined ? "opacity-60" : undefined}
      >
        <CardContent className="flex flex-col gap-1.5 p-3">
          <div className="flex items-start justify-between gap-2">
            <Link
              to={`/app/${entity}/${encodeURIComponent(id)}`}
              className="min-w-0 flex-1 truncate text-sm font-medium hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {title}
            </Link>
            {!readOnly && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button
                    type="button"
                    aria-label={`Move ${title} to another column`}
                    className="inline-flex min-h-[32px] min-w-[32px] max-md:min-h-[44px] max-md:min-w-[44px] shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <MoreHorizontal className="size-4" aria-hidden="true" />
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" aria-label={`Move ${title} to`}>
                  {allColumns
                    .filter((target) => target !== renderedColumn)
                    .map((target) => (
                      <DropdownMenuItem key={target} onSelect={() => onMove(record, target)}>
                        Move to {choiceLabel(groupField, target)}
                      </DropdownMenuItem>
                    ))}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
          {cardFields.map((field) => {
            const value = record[field];
            if (value === null || value === undefined || value === "") return null;
            return (
              <p key={field} className="truncate text-sm text-muted-foreground">
                {displayValue(fieldOf(meta, field), value, language)}
              </p>
            );
          })}
          {badgeFields.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {badgeFields.map((field) => {
                const value = record[field];
                if (typeof value !== "string" || value === "") return null;
                return (
                  <StatusBadge key={field} tone={toneForValue(value)}>
                    {choiceLabel(fieldOf(meta, field), value)}
                  </StatusBadge>
                );
              })}
            </div>
          )}
          {optimisticColumn !== undefined && (
            <p className="text-xs text-muted-foreground" role="status">
              Moving to {choiceLabel(groupField, optimisticColumn)}…
            </p>
          )}
          <span className="sr-only">
            In column {choiceLabel(groupField, renderedColumn)}
            {readOnly ? ". Moving is disabled: the group field is read-only." : "."}
          </span>
        </CardContent>
      </Card>
    </li>
  );
}
