import {
  startOfLocalDay,
  useTimeZone,
  type CalendarConfig,
  type Document,
  type EntityMeta,
} from "@justerp/engine";
import { Button } from "@justerp/ui";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useMemo, useState, type JSX } from "react";
import { Link, useNavigate } from "react-router-dom";
import { CustomizeButton } from "../customization/CustomizeDialog.js";
import { useDocumentList, useEntityMeta, useEntityView } from "../engine/metadata.js";
import { useRealtimeInvalidation } from "../engine/realtime.js";
import {
  currentDay,
  dayKeyOfDate,
  eventTitle,
  groupEventsByDay,
  monthGrid,
  parseCalendarConfig,
  prefillForDay,
  visibleDays,
  weekDays,
  type CalendarMode,
} from "./calendar.js";
import { useTitledRecords } from "./useTitledRecords.js";

const PAGE_LIMIT = 200;

function monthLabel(anchor: Date): string {
  return anchor.toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

function shiftAnchor(anchor: Date, mode: CalendarMode, direction: 1 | -1): Date {
  const next = new Date(anchor.getFullYear(), anchor.getMonth(), anchor.getDate());
  if (mode === "month") {
    next.setMonth(next.getMonth() + direction);
    return next;
  }
  next.setDate(next.getDate() + direction * (mode === "week" ? 7 : 1));
  return next;
}

function rangeOf(anchor: Date, mode: CalendarMode): { start: string; end: string } {
  const days = visibleDays(anchor, mode);
  const first = days[0] ?? anchor;
  const last = days[days.length - 1] ?? anchor;
  const end = new Date(last.getFullYear(), last.getMonth(), last.getDate() + 1);
  return { start: dayKeyOfDate(first), end: dayKeyOfDate(end) };
}

export interface CalendarViewProps {
  entity: string;
}

/**
 * Metadata-driven calendar (issue #56): month, week and day modes over a
 * date/datetime field, one range-filtered request per navigation, event
 * click opens the form and empty-day click creates prefilled. Under
 * 768px the grid falls back to an agenda list.
 */
export function CalendarView({ entity }: CalendarViewProps): JSX.Element {
  const metaQuery = useEntityMeta(entity);
  const viewQuery = useEntityView(entity, "calendar");
  useRealtimeInvalidation({ entities: [entity] });
  const [opened, setAnchor] = useState<Date | null>(null);
  const zone = useTimeZone();
  // Until the person goes elsewhere it is today, which the zone decides.
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `currentDay` reads the zone itself
  const today = useMemo(() => currentDay(), [zone]);
  const anchor = opened ?? today;
  const [mode, setMode] = useState<CalendarMode>("month");

  const meta = metaQuery.data?.data;
  const stored = useMemo(
    () => parseCalendarConfig(viewQuery.data?.data.layout ?? null),
    [viewQuery.data],
  );
  const config: CalendarConfig | null = useMemo(() => {
    if (meta === undefined) return null;
    if (stored !== null) {
      const field = meta.fields.find((item) => item.name === stored.date_field);
      if (field !== undefined && (field.type === "date" || field.type === "datetime")) {
        return stored;
      }
      return null;
    }
    const fallback = meta.fields.find((item) => item.type === "date" || item.type === "datetime");
    return fallback === undefined
      ? null
      : {
          id: "cal_synthesized",
          date_field: fallback.name,
          title_field: meta.title_field ?? undefined,
        };
  }, [meta, stored]);

  const range = useMemo(() => rangeOf(anchor, mode), [anchor, mode]);
  const isMoment =
    meta?.fields.find(({ name }) => name === config?.date_field)?.type === "datetime";
  const filters = useMemo<Record<string, unknown> | undefined>(() => {
    if (config === null) return undefined;
    // A day of the calendar is a day where the person is.
    const bound = (day: string): string => (isMoment ? (startOfLocalDay(day) ?? day) : day);
    return {
      and: [
        { field: config.date_field, op: ">=", value: bound(range.start) },
        { field: config.date_field, op: "<", value: bound(range.end) },
      ],
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `startOfLocalDay` reads the zone itself
  }, [config, range, isMoment, zone]);
  const listQuery = useDocumentList(entity, { filters, limit: PAGE_LIMIT });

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
  if (meta === undefined || viewQuery.isPending) return <p role="status">Loading…</p>;
  if (config === null) {
    return (
      <div role="alert">
        <p>No calendar view is available for {meta.label}.</p>
        <p className="text-sm text-muted-foreground">
          The entity needs a date field, or a `calendar` layout naming one.
        </p>
      </div>
    );
  }

  return (
    <section aria-label={`${meta.label} calendar`}>
      <CalendarHeader
        entity={entity}
        label={meta.label}
        anchor={anchor}
        mode={mode}
        onAnchor={setAnchor}
        onMode={setMode}
      />
      {listQuery.isPending ? (
        <p role="status">Loading events…</p>
      ) : listQuery.isError ? (
        <div role="alert">
          <p>Could not load events.</p>
          <p className="text-sm text-muted-foreground">
            {listQuery.error instanceof Error ? listQuery.error.message : "Unknown error"}
          </p>
          <Button type="button" variant="outline" onClick={() => void listQuery.refetch()}>
            Retry
          </Button>
        </div>
      ) : (
        <CalendarBody
          entity={entity}
          meta={meta}
          config={config}
          anchor={anchor}
          mode={mode}
          records={listQuery.data.items}
        />
      )}
    </section>
  );
}

function CalendarHeader({
  entity,
  label,
  anchor,
  mode,
  onAnchor,
  onMode,
}: {
  entity: string;
  label: string;
  anchor: Date;
  mode: CalendarMode;
  onAnchor: (date: Date) => void;
  onMode: (mode: CalendarMode) => void;
}): JSX.Element {
  const navigate = useNavigate();
  return (
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
      <div className="min-w-0">
        <h1 className="break-words text-2xl font-semibold tracking-tight max-md:sr-only">
          {label}
        </h1>
        <p aria-live="polite" className="text-sm text-muted-foreground">
          {mode === "month"
            ? monthLabel(anchor)
            : anchor.toLocaleDateString(undefined, { dateStyle: "medium" })}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2 md:shrink-0">
        <div role="group" aria-label="Calendar mode" className="flex gap-1">
          {(["month", "week", "day"] as const).map((candidate) => (
            <Button
              key={candidate}
              type="button"
              variant={mode === candidate ? "secondary" : "ghost"}
              size="sm"
              aria-pressed={mode === candidate}
              onClick={() => onMode(candidate)}
            >
              {candidate[0]?.toUpperCase()}
              {candidate.slice(1)}
            </Button>
          ))}
        </div>
        <div role="group" aria-label="Change period" className="flex gap-1">
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label={`Previous ${mode}`}
            onClick={() => onAnchor(shiftAnchor(anchor, mode, -1))}
          >
            <ChevronLeft className="size-4" aria-hidden="true" />
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={() => onAnchor(currentDay())}>
            Today
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label={`Next ${mode}`}
            onClick={() => onAnchor(shiftAnchor(anchor, mode, 1))}
          >
            <ChevronRight className="size-4" aria-hidden="true" />
          </Button>
        </div>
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

interface BodyProps {
  entity: string;
  meta: EntityMeta;
  config: CalendarConfig;
  anchor: Date;
  mode: CalendarMode;
  records: Document[];
}

function CalendarBody({ entity, meta, config, anchor, mode, records }: BodyProps): JSX.Element {
  const titleFields = useMemo(
    () => meta.fields.filter(({ name }) => [config.title_field, meta.title_field].includes(name)),
    [meta, config],
  );
  const titled = useTitledRecords(titleFields, records);
  const navigate = useNavigate();
  const groups = useMemo(
    () => groupEventsByDay(titled, config.date_field),
    [titled, config.date_field],
  );

  function createOn(day: Date): void {
    const params = new URLSearchParams({ [config.date_field]: prefillForDay(day) });
    void navigate(`/app/${entity}/new?${params.toString()}`);
  }

  if (mode === "month") {
    const weeks = monthGrid(anchor.getFullYear(), anchor.getMonth());
    return (
      <>
        {/* Agenda replaces the grid on narrow screens (375px friendly). */}
        <div className="md:hidden">
          <AgendaList
            entity={entity}
            meta={meta}
            config={config}
            days={weeks.flatMap((week) => week.map((cell) => cell.date))}
            groups={groups}
            onCreate={createOn}
          />
        </div>
        <div className="hidden md:block" role="grid" aria-label="Month view" aria-rowcount={6}>
          <div role="row" className="grid grid-cols-7 gap-px">
            {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((name) => (
              <div
                key={name}
                role="columnheader"
                className="px-2 py-1 text-xs font-medium text-muted-foreground"
              >
                {name}
              </div>
            ))}
          </div>
          {weeks.map((week, index) => (
            // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
            <div key={index} role="row" className="grid grid-cols-7 gap-px">
              {week.map((cell) => (
                <DayCell
                  key={cell.key}
                  entity={entity}
                  meta={meta}
                  config={config}
                  date={cell.date}
                  inMonth={cell.inMonth}
                  events={groups.get(cell.key) ?? []}
                  onCreate={createOn}
                />
              ))}
            </div>
          ))}
        </div>
      </>
    );
  }

  const days = mode === "week" ? weekDays(anchor) : [anchor];
  return (
    <ol aria-label={mode === "week" ? "Week view" : "Day view"} className="flex flex-col gap-2">
      {days.map((day) => {
        const key = dayKeyOfDate(day);
        return (
          <li key={key} className="rounded-xl border border-border bg-card p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold">
                {day.toLocaleDateString(undefined, {
                  weekday: "long",
                  month: "long",
                  day: "numeric",
                })}
              </h2>
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid={`create-event-${key}`}
                onClick={() => createOn(day)}
              >
                Add event
              </Button>
            </div>
            <EventList
              entity={entity}
              meta={meta}
              config={config}
              events={groups.get(key) ?? []}
              emptyText="No events this day."
            />
          </li>
        );
      })}
    </ol>
  );
}

function DayCell({
  entity,
  meta,
  config,
  date,
  inMonth,
  events,
  onCreate,
}: {
  entity: string;
  meta: EntityMeta;
  config: CalendarConfig;
  date: Date;
  inMonth: boolean;
  events: Document[];
  onCreate: (day: Date) => void;
}): JSX.Element {
  const todayKey = dayKeyOfDate(currentDay());
  const isToday = dayKeyOfDate(date) === todayKey;
  return (
    <div
      role="gridcell"
      aria-label={date.toLocaleDateString(undefined, { dateStyle: "medium" })}
      className={`min-h-24 rounded-lg border border-border p-1 ${inMonth ? "bg-card" : "bg-muted/40"}`}
    >
      <div className="flex items-center justify-between">
        <span
          className={`inline-flex size-6 items-center justify-center rounded-full text-xs tabular-nums ${
            isToday ? "bg-primary font-semibold text-primary-foreground" : "text-muted-foreground"
          }`}
          aria-current={isToday ? "date" : undefined}
        >
          {date.getDate()}
        </span>
        <button
          type="button"
          data-testid={`create-event-${dayKeyOfDate(date)}`}
          aria-label={`Create event on ${date.toLocaleDateString(undefined, { dateStyle: "medium" })}`}
          onClick={() => onCreate(date)}
          className="inline-flex min-h-[28px] min-w-[28px] max-md:min-h-[44px] max-md:min-w-[44px] items-center justify-center rounded-md text-base leading-none text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span aria-hidden="true">+</span>
        </button>
      </div>
      <EventList
        entity={entity}
        meta={meta}
        config={config}
        events={events.slice(0, 3)}
        emptyText=""
      />
      {events.length > 3 && (
        <p className="px-1 text-xs text-muted-foreground">+{events.length - 3} more</p>
      )}
    </div>
  );
}

function EventList({
  entity,
  meta,
  config,
  events,
  emptyText,
}: {
  entity: string;
  meta: EntityMeta;
  config: CalendarConfig;
  events: Document[];
  emptyText: string;
}): JSX.Element {
  if (events.length === 0) {
    // eslint-disable-next-line react/jsx-no-useless-fragment -- an empty element keeps the JSX.Element return type
    return emptyText === "" ? <></> : <p className="text-sm text-muted-foreground">{emptyText}</p>;
  }
  return (
    <ul className="flex flex-col gap-1">
      {events.map((record) => {
        // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
        const id = String(record.id ?? "");
        const colorBy = config.color_by === undefined ? null : record[config.color_by];
        return (
          <li key={id}>
            <Link
              to={`/app/${entity}/${encodeURIComponent(id)}`}
              className="flex min-h-[44px] items-center gap-1.5 truncate rounded-md bg-primary-soft px-1.5 py-1 text-xs hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {typeof colorBy === "string" && colorBy !== "" && (
                <span
                  aria-hidden="true"
                  data-testid={`event-dot-${id}`}
                  data-tone={toneForEvent(colorBy)}
                  className="size-2 shrink-0 rounded-full bg-current text-primary"
                />
              )}
              <span className="truncate">{eventTitle(record, meta, config)}</span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/** Keyword-based dot tone, mirroring the list/board status treatment. */
export function toneForEvent(value: string): "success" | "info" | "danger" | "neutral" {
  const normalized = value.toLowerCase();
  if (/active|paid|approved|success|complet|shipped/.test(normalized)) return "success";
  if (/pending|lead|new|trial|draft|progress/.test(normalized)) return "info";
  if (/fail|error|overdue|cancel|block|bann/.test(normalized)) return "danger";
  return "neutral";
}

function AgendaList({
  entity,
  meta,
  config,
  days,
  groups,
  onCreate,
}: {
  entity: string;
  meta: EntityMeta;
  config: CalendarConfig;
  days: Date[];
  groups: Map<string, Document[]>;
  onCreate: (day: Date) => void;
}): JSX.Element {
  // Only days with events render, so the agenda stays scannable.
  const entries = days.filter((day) => {
    const key = dayKeyOfDate(day);
    return (groups.get(key) ?? []).length > 0;
  });
  if (entries.length === 0) {
    return <p role="status">No events in this period.</p>;
  }
  return (
    <ol aria-label="Agenda" className="flex flex-col gap-2">
      {entries.map((day) => {
        const key = dayKeyOfDate(day);
        return (
          <li key={key} className="rounded-xl border border-border bg-card p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold">
                {day.toLocaleDateString(undefined, {
                  weekday: "short",
                  month: "short",
                  day: "numeric",
                })}
              </h2>
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid={`create-event-${key}`}
                onClick={() => onCreate(day)}
              >
                Add event
              </Button>
            </div>
            <EventList
              entity={entity}
              meta={meta}
              config={config}
              events={groups.get(key) ?? []}
              emptyText=""
            />
          </li>
        );
      })}
    </ol>
  );
}
