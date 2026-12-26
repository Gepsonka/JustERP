import { IfFeature, useSessionStore, type EntityMeta, type LayoutNode } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { Calendar, Kanban, List } from "lucide-react";
import { Fragment, useEffect, useMemo, useState, type JSX } from "react";
import { useSearchParams } from "react-router-dom";
import { useEntityMeta, useEntityView } from "../engine/metadata.js";
import { parseCalendarConfig } from "./calendar.js";
import { CalendarView } from "./CalendarView.js";
import { groupFieldOf, parseKanbanConfig } from "./kanban.js";
import { KanbanView } from "./KanbanView.js";
import { ListView } from "./ListView.js";

export type RecordViewKind = "list" | "kanban" | "calendar";

const VIEW_PARAM = "view";
const VIEW_CHOICES: { kind: RecordViewKind; label: string; Icon: typeof List }[] = [
  { kind: "list", label: "List", Icon: List },
  { kind: "kanban", label: "Kanban", Icon: Kanban },
  { kind: "calendar", label: "Calendar", Icon: Calendar },
];

function storageKey(tenantId: string | null, userId: string | null, entity: string): string {
  return `justerp.record-view:${tenantId ?? "?"}:${userId ?? "?"}:${entity}`;
}

function readStoredChoice(key: string): RecordViewKind | null {
  try {
    const raw = window.localStorage.getItem(key);
    return raw === "kanban" || raw === "calendar" || raw === "list" ? raw : null;
  } catch {
    // Private mode / no storage: fall back to the list every time.
    return null;
  }
}

function writeStoredChoice(key: string, kind: RecordViewKind): void {
  try {
    window.localStorage.setItem(key, kind);
  } catch {
    // Storage is a convenience, never a requirement.
  }
}

/** First date/datetime field, for the synthesized calendar fallback. */
function firstDateField(meta: EntityMeta): string | null {
  const found = meta.fields.find((field) => field.type === "date" || field.type === "datetime");
  return found?.name ?? null;
}

/** Views the entity really offers: stored layouts, plus date-driven calendar. */
export function availableViews(
  meta: EntityMeta,
  kanbanLayout: LayoutNode[] | null,
  calendarLayout: LayoutNode[] | null,
): RecordViewKind[] {
  const kinds: RecordViewKind[] = ["list"];
  const kanban = parseKanbanConfig(kanbanLayout);
  if (kanban !== null && groupFieldOf(meta, kanban.group_by) !== undefined) {
    kinds.push("kanban");
  }
  const calendar = parseCalendarConfig(calendarLayout);
  const storedDate =
    calendar === null
      ? null
      : (meta.fields.find((field) => field.name === calendar.date_field) ?? null);
  if (
    (storedDate !== null && (storedDate.type === "date" || storedDate.type === "datetime")) ||
    (calendar === null && firstDateField(meta) !== null)
  ) {
    kinds.push("calendar");
  }
  return kinds;
}

export interface EntityViewsProps {
  entity: string;
}

/**
 * Record views with a switcher (issue #56): tabs for List / Kanban /
 * Calendar, shown only for the views the entity really has. The choice
 * deep-links through `?view=` and is remembered per entity per user in
 * localStorage (storage failures fall back to the list).
 */
export function EntityViews({ entity }: EntityViewsProps): JSX.Element {
  const metaQuery = useEntityMeta(entity);
  const kanbanQuery = useEntityView(entity, "kanban");
  const calendarQuery = useEntityView(entity, "calendar");
  const tenantId = useSessionStore((state) => state.tenantId);
  const userId = useSessionStore((state) => state.userId);
  const [searchParams, setSearchParams] = useSearchParams();
  const [choice, setChoice] = useState<RecordViewKind | null>(null);

  const meta = metaQuery.data?.data;
  const kinds = useMemo<RecordViewKind[] | null>(() => {
    if (meta === undefined) return null;
    if (kanbanQuery.isPending || calendarQuery.isPending) return null;
    return availableViews(
      meta,
      kanbanQuery.data?.data.layout ?? null,
      calendarQuery.data?.data.layout ?? null,
    );
  }, [meta, kanbanQuery.isPending, kanbanQuery.data, calendarQuery.isPending, calendarQuery.data]);

  const key = storageKey(tenantId, userId, entity);
  const active: RecordViewKind = kinds === null ? "list" : (choice ?? "list");

  // Resolve once the metadata lands: URL param wins, then the stored
  // choice, then the list — each clamped to what the entity offers.
  useEffect(() => {
    if (kinds === null || choice !== null) return;
    const param = searchParams.get(VIEW_PARAM);
    const fromParam = param === "kanban" || param === "calendar" || param === "list" ? param : null;
    if (fromParam !== null && kinds.includes(fromParam)) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setChoice(fromParam);
      return;
    }
    const stored = readStoredChoice(key);
    setChoice(stored !== null && kinds.includes(stored) ? stored : "list");
  }, [kinds, choice, searchParams, key]);

  // A removed view (or a fresh entity) drops back to the list.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    if (kinds !== null && choice !== null && !kinds.includes(choice)) setChoice("list");
  }, [kinds, choice]);

  if (metaQuery.isPending || kinds === null) return <p role="status">Loading…</p>;
  if (metaQuery.isError) {
    return (
      <div role="alert">
        <p>Could not load {entity}.</p>
        <p className="text-sm text-muted-foreground">
          {metaQuery.error instanceof Error ? metaQuery.error.message : "Unknown error"}
        </p>
        <Button type="button" variant="outline" onClick={() => void metaQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }

  function select(kind: RecordViewKind): void {
    setChoice(kind);
    writeStoredChoice(key, kind);
    const next = new URLSearchParams(searchParams);
    next.set(VIEW_PARAM, kind);
    setSearchParams(next, { replace: true });
  }

  return (
    <div>
      {kinds.length > 1 && (
        <div
          role="group"
          aria-label="Views"
          className="mb-3 flex flex-wrap items-center gap-1 rounded-lg border border-border bg-muted p-1 sm:w-fit"
        >
          {VIEW_CHOICES.filter((view) => kinds.includes(view.kind)).map((view) => {
            const button = (
              <Button
                type="button"
                variant={active === view.kind ? "secondary" : "ghost"}
                size="sm"
                aria-pressed={active === view.kind}
                onClick={() => select(view.kind)}
                className="gap-1.5"
              >
                <view.Icon className="size-4" aria-hidden="true" />
                {view.label}
              </Button>
            );
            // Renderer-gated controls (§9.12): the switcher hides Kanban
            // and Calendar while their kernel feature is unavailable —
            // hidden, never shown broken — while deep links keep working.
            if (view.kind === "list") return <Fragment key={view.kind}>{button}</Fragment>;
            return (
              <IfFeature
                key={view.kind}
                id={view.kind === "kanban" ? "views.kanban" : "views.calendar"}
              >
                {button}
              </IfFeature>
            );
          })}
        </div>
      )}
      {active === "kanban" ? (
        <KanbanView key={`${entity}:kanban`} entity={entity} />
      ) : active === "calendar" ? (
        <CalendarView key={`${entity}:calendar`} entity={entity} />
      ) : (
        <ListView key={entity} entity={entity} />
      )}
    </div>
  );
}
