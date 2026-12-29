/**
 * The one place on the web that knows in which time zone the person reads and
 * types (issue #538). The API stores moments in UTC; a date without a time is a
 * day and stays that day everywhere.
 *
 * The zone is the one the server found for the person (their profile, else their
 * company), else the device's. When the clocks change an hour is missing or
 * comes twice; `erp_core/time_zones.py` decides those the same way.
 *
 * ESLint refuses the methods of `Date` that go by the device's zone everywhere
 * else. A day of a calendar is a `Date` at its midnight in UTC (`dateOfDay`).
 */
import { useSyncExternalStore } from "react";

/** `2026-03-04`, with or without a time, but without an offset. */
const WITHOUT_ZONE = /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const DAY_MS = 86_400_000;

// ---------------------------------------------------------------------------
// Which zone
// ---------------------------------------------------------------------------
let chosen: string | null = null;
const listeners = new Set<() => void>();

/** The zone the device is set to. */
export function deviceTimeZone(): string {
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- a device whose zone has no name gives none
  return new Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC";
}

/** Whether this browser knows a zone by that name. */
export function isTimeZone(name: string): boolean {
  try {
    clockOf(name);
    return true;
  } catch {
    return false;
  }
}

/** The person's zone. */
export function timeZone(): string {
  return chosen ?? deviceTimeZone();
}

/** Use the zone set for the person or their company; `null` is the device's. */
export function setTimeZone(name: string | null): void {
  const next = name !== null && isTimeZone(name) ? name : null;
  if (next === chosen) return;
  chosen = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** `timeZone()` for a component that shows times: it renders again on a change. */
export function useTimeZone(): string {
  return useSyncExternalStore(subscribe, timeZone, timeZone);
}

// ---------------------------------------------------------------------------
// Moments and the clock on the wall
// ---------------------------------------------------------------------------
const clocks = new Map<string, Intl.DateTimeFormat>();

function clockOf(zone: string): Intl.DateTimeFormat {
  let clock = clocks.get(zone);
  if (clock === undefined) {
    clock = new Intl.DateTimeFormat("en-u-ca-gregory-nu-latn", {
      timeZone: zone,
      era: "short",
      year: "numeric",
      month: "numeric",
      day: "numeric",
      hour: "numeric",
      minute: "numeric",
      second: "numeric",
      hourCycle: "h23",
    });
    clocks.set(zone, clock);
  }
  return clock;
}

/** What the clock on the wall shows at `at`, written as if it were UTC. */
function wallAt(at: number): number {
  const parts: Record<string, string> = {};
  for (const { type, value } of clockOf(timeZone()).formatToParts(at)) parts[type] = value;
  const year = parts.era === "BC" ? 1 - Number(parts.year) : Number(parts.year);
  // Not `Date.UTC(year, …)`, which takes the year 20 for 1920.
  const wall = new Date(0);
  wall.setUTCFullYear(year, Number(parts.month) - 1, Number(parts.day));
  wall.setUTCHours(Number(parts.hour), Number(parts.minute), Number(parts.second));
  return wall.getTime();
}

/** How far the wall clock is ahead of UTC at `at`, in milliseconds. */
const offsetAt = (at: number): number => wallAt(at) - Math.floor(at / 1000) * 1000;

/**
 * When the wall clock shows `wall`: once, twice (the earlier first), or never
 * (`exists` is false). A missing time is moved on by the length of the gap.
 */
function timesOf(wall: number): { times: number[]; exists: boolean } {
  const before = offsetAt(wall - DAY_MS);
  const after = offsetAt(wall + DAY_MS);
  const times = [...new Set([wall - before, wall - after])]
    .filter((at) => wallAt(at) === wall)
    .sort((a, b) => a - b);
  return times.length > 0 ? { times, exists: true } : { times: [wall - before], exists: false };
}

/** The moment a value means, or `null`. Without an offset it is UTC, as in the API. */
export function parseMoment(value: unknown): Date | null {
  if (typeof value !== "string") return null;
  const text = value.trim();
  // A day alone already is UTC for `Date`.
  const moment = new Date(WITHOUT_ZONE.test(text) && text.length > 10 ? `${text}Z` : text);
  return Number.isNaN(moment.getTime()) ? null : moment;
}

/**
 * The moment as a `datetime-local` input holds it: the person's time, with
 * seconds only if there are any, which is how the browser itself writes it.
 */
export function toLocalInput(moment: Date): string {
  const text = new Date(wallAt(moment.getTime())).toISOString().slice(0, 19);
  return text.endsWith(":00") ? text.slice(0, 16) : text;
}

/** Whether the person's clock shows seconds then; old offsets have some of their own. */
export function hasSeconds(moment: Date): boolean {
  return wallAt(moment.getTime()) % 60_000 !== 0;
}

/** What a `datetime-local` input says, as if it were UTC; `NaN` if it is no time. */
const wallOf = (text: string): number =>
  WITHOUT_ZONE.test(text) ? Date.parse(text.length > 10 ? `${text}Z` : text) : Number.NaN;

/**
 * What a `datetime-local` input says, as the API writes a moment.
 *
 * An hour that comes twice is the first one, unless a value from before was on
 * the same day after the change: editing the minutes must not move it by an hour.
 * `previous` are those values, the latest first. One of them that stood in the
 * doubled hour itself says which of the two is meant, whatever stood in the box
 * in between: typing the hour again passes through other times.
 */
export function fromLocalInput(text: string, ...previous: unknown[]): string | null {
  const wall = wallOf(text);
  if (Number.isNaN(wall)) return null;
  const { times } = timesOf(wall);
  const sameDay = previous
    .map(parseMoment)
    .filter((moment): moment is Date => moment !== null && dayOf(moment) === text.slice(0, 10));
  const before = sameDay.find((moment) => offsetNote(moment) !== null) ?? sameDay[0];
  const kept = before && times.find((at) => offsetAt(at) === offsetAt(before.getTime()));
  const at = kept ?? times[0] ?? wall;
  return new Date(at).toISOString().replace(/\.\d+Z$/, "+00:00");
}

/** Whether the clocks skip what a `datetime-local` input says. */
export function isSkipped(text: string): boolean {
  const wall = wallOf(text);
  return !Number.isNaN(wall) && !timesOf(wall).exists;
}

/** `UTC+2` for a moment whose hour comes twice on its day, else `null`. */
export function offsetNote(moment: Date): string | null {
  const at = moment.getTime();
  if (timesOf(wallAt(at)).times.length < 2) return null;
  const minutes = Math.round(offsetAt(at) / 60_000);
  const rest = Math.abs(minutes) % 60;
  const hours = Math.floor(Math.abs(minutes) / 60);
  return `UTC${minutes < 0 ? "-" : "+"}${hours}${rest === 0 ? "" : `:${String(rest).padStart(2, "0")}`}`;
}

/** Behind a time that is shown: which one it is, if its hour comes twice. */
export function withOffsetNote(text: string, moment: Date): string {
  const note = offsetNote(moment);
  return note === null ? text : `${text} (${note})`;
}

// ---------------------------------------------------------------------------
// Days
// ---------------------------------------------------------------------------
/** The first moment of a day (`YYYY-MM-DD`) where the person is. */
export function startOfLocalDay(day: string): string | null {
  return fromLocalInput(`${day}T00:00`);
}

/** The day (`YYYY-MM-DD`) a moment falls on where the person is. */
export function dayOf(moment: Date): string {
  return toLocalInput(moment).slice(0, 10);
}

/** The day it is where the person is, for defaults and comparisons. */
export function today(): string {
  return dayOf(new Date());
}

/** A day (`YYYY-MM-DD`) for a calendar: midnight in UTC, whatever the zone. */
export function dateOfDay(day: string): Date | null {
  return isDay(day) ? parseMoment(day) : null;
}

/** The day (`YYYY-MM-DD`) that `dateOfDay` made a `Date` of, `days` later. */
export function dayOfDate(date: Date, days = 0): string {
  return new Date(date.getTime() + days * DAY_MS).toISOString().slice(0, 10);
}

/** Whether a text is a day without a time, which no zone moves. */
export function isDay(text: string): boolean {
  return DAY.test(text.trim());
}
