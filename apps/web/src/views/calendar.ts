import {
  dateOfDay,
  dayOf,
  dayOfDate,
  parseMoment,
  today,
  type CalendarConfig,
  type Document,
  type EntityMeta,
  type LayoutNode,
} from "@justerp/engine";

/**
 * Calendar date math (issue #56).
 *
 * Timezone assumption: `date` fields are plain `YYYY-MM-DD` calendar days
 * and never shift — the event belongs to that day for every viewer.
 * `datetime` fields are UTC instants shown in the viewer's time zone;
 * grouping uses the day they fall on there. Tests pin both edges (month
 * boundaries, UTC midnight ± timezone offset). The `Date` of a calendar day is
 * its midnight in UTC (`dateOfDay`) and stands for the day alone.
 */

function findCalendar(nodes: LayoutNode[]): CalendarConfig | null {
  for (const node of nodes) {
    if ("calendar" in node) return node.calendar;
    if ("tab" in node || "section" in node) {
      const found = findCalendar(node.children ?? []);
      if (found !== null) return found;
    }
  }
  return null;
}

/** Calendar config from the compiled calendar layout, or `null` when absent. */
export function parseCalendarConfig(layout: LayoutNode[] | null): CalendarConfig | null {
  if (layout === null) return null;
  return findCalendar(layout);
}

/** `YYYY-MM-DD` of a calendar day. */
export function dayKeyOfDate(date: Date): string {
  return dayOfDate(date);
}

/** The calendar day `days` after `date`. */
export function addDays(date: Date, days: number): Date {
  return dateOfDay(dayOfDate(date, days)) ?? date;
}

/** The same day `months` later; one that this month does not have runs into the next. */
export function addMonths(date: Date, months: number): Date {
  return new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + months, date.getUTCDate()));
}

/** A calendar day as text in the language of the browser. */
export function dayLabel(date: Date, style: Intl.DateTimeFormatOptions): string {
  return new Intl.DateTimeFormat(undefined, { ...style, timeZone: "UTC" }).format(date);
}

/**
 * Local day key for a stored value: plain `YYYY-MM-DD` (or its prefix)
 * stays as-is; anything else parses as an instant and renders in local
 * time. Returns `null` when the value carries no date.
 */
export function eventDayKey(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (trimmed === "") return null;
  const plain = /^(\d{4})-(\d{2})-(\d{2})/.exec(trimmed);
  if (plain !== null && trimmed.length <= 10) {
    return `${plain[1]}-${plain[2]}-${plain[3]}`;
  }
  const moment = parseMoment(trimmed);
  return moment === null ? null : dayOf(moment);
}

/** Today where the viewer is, as a calendar day. */
export function currentDay(): Date {
  return dateOfDay(today()) ?? new Date();
}

export interface MonthCell {
  key: string;
  date: Date;
  inMonth: boolean;
}

/**
 * Six-by-seven month grid (always 42 cells, Monday-first rows): leading
 * days from the previous month and trailing days from the next fill the
 * frame so every row is complete.
 */
export function monthGrid(year: number, month: number): MonthCell[][] {
  const first = new Date(Date.UTC(year, month, 1));
  // Monday-first offset: Sunday (0) trails the row with six leading cells.
  const lead = (first.getUTCDay() + 6) % 7;
  const cells: MonthCell[] = [];
  for (let index = 0; index < 42; index += 1) {
    const date = addDays(first, index - lead);
    cells.push({
      key: dayKeyOfDate(date),
      date,
      inMonth: date.getUTCMonth() === month,
    });
  }
  const weeks: MonthCell[][] = [];
  for (let week = 0; week < 6; week += 1) {
    weeks.push(cells.slice(week * 7, week * 7 + 7));
  }
  return weeks;
}

/** Seven days starting Monday of the week holding `anchor`. */
export function weekDays(anchor: Date): Date[] {
  const monday = addDays(anchor, -((anchor.getUTCDay() + 6) % 7));
  return Array.from({ length: 7 }, (_, index) => addDays(monday, index));
}

export type CalendarMode = "month" | "week" | "day";

/** Visible days for one mode around the anchor date. */
export function visibleDays(anchor: Date, mode: CalendarMode): Date[] {
  if (mode === "day") {
    return [anchor];
  }
  if (mode === "week") return weekDays(anchor);
  return monthGrid(anchor.getUTCFullYear(), anchor.getUTCMonth()).flatMap((week) =>
    week.map((cell) => cell.date),
  );
}

/** Group records by the local day of their date field value. */
export function groupEventsByDay(records: Document[], dateField: string): Map<string, Document[]> {
  const groups = new Map<string, Document[]>();
  for (const record of records) {
    const key = eventDayKey(record[dateField]);
    if (key === null) continue;
    const bucket = groups.get(key);
    if (bucket === undefined) groups.set(key, [record]);
    else bucket.push(record);
  }
  return groups;
}

/** Event title: explicit title field, entity title field, `name`, then id. */
export function eventTitle(record: Document, meta: EntityMeta, config: CalendarConfig): string {
  const candidates = [config.title_field, meta.title_field, "name"].filter(
    (field): field is string => typeof field === "string" && field !== "",
  );
  for (const field of candidates) {
    const value = record[field];
    if (typeof value === "string" && value !== "") return value;
  }
  // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
  return String(record.id ?? "?");
}

/** `YYYY-MM-DD` prefill for "create on this day" (matches `date` fields). */
export function prefillForDay(date: Date): string {
  return dayKeyOfDate(date);
}
