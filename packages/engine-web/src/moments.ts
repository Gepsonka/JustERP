/**
 * The value of a `datetime` field: the API stores a moment, the person sees and
 * types the time of their device's time zone. Every place that shows or edits
 * one goes through here, so all of them show the same time.
 */

/** `2026-03-04`, with or without a time, but without an offset. */
const WITHOUT_ZONE = /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$/;

/** The moment a value means, or `null`. Without an offset it is UTC, as in the API. */
export function parseMoment(value: unknown): Date | null {
  if (typeof value !== "string") return null;
  const text = value.trim();
  // A day alone already is UTC for `Date`.
  const moment = new Date(WITHOUT_ZONE.test(text) && text.length > 10 ? `${text}Z` : text);
  return Number.isNaN(moment.getTime()) ? null : moment;
}

const pad = (value: number, length = 2): string => String(value).padStart(length, "0");

/**
 * The moment as a `datetime-local` input holds it: local time, with seconds
 * only if there are any, which is how the browser itself writes it.
 */
export function toLocalInput(moment: Date): string {
  const day = `${pad(moment.getFullYear(), 4)}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())}`;
  const time = `${pad(moment.getHours())}:${pad(moment.getMinutes())}`;
  return `${day}T${time}${moment.getSeconds() === 0 ? "" : `:${pad(moment.getSeconds())}`}`;
}

/**
 * What a `datetime-local` input says, as the API writes a moment.
 *
 * When summer time ends an hour comes twice. `previous`, the value so far,
 * decides which one is meant: a change of the minutes must not move it by an
 * hour. A time that summer time leaves out becomes the one an hour later.
 */
export function fromLocalInput(text: string, previous?: unknown): string | null {
  const typed = new Date(text);
  if (Number.isNaN(typed.getTime())) return null;
  const before = parseMoment(previous);
  const sameOffset =
    before === null
      ? typed
      : new Date(Date.parse(`${text}Z`) + before.getTimezoneOffset() * 60_000);
  const moment = toLocalInput(sameOffset) === toLocalInput(typed) ? sameOffset : typed;
  return moment.toISOString().replace(/\.\d+Z$/, "+00:00");
}

/** The first moment of a local day (`YYYY-MM-DD`). */
export function startOfLocalDay(day: string): string | null {
  return fromLocalInput(`${day}T00:00`);
}
