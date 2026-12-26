import type { LinkOption } from "./LinkWidget.js";
import { onlyMatch } from "./useLinkSearch.js";

/** Which link of the form: a field, or a column of one row of a table field. */
export interface LinkPlace {
  field: string;
  /** For a cell: the table field and the key of the row, which stays with the row when it moves. */
  row?: { table: string; key: string };
}

/**
 * `searching` until the answer is there. The others need the person: nothing
 * matched, several records did, or the search itself failed.
 */
export type PendingLinkState = "searching" | "none" | "several" | "failed";

/** A text typed into a link that has not become a record (yet). */
export interface PendingLink {
  place: LinkPlace;
  text: string;
  /** The id the field holds meanwhile. */
  value: string | null;
  state: PendingLinkState;
}

export interface LinkQuestion {
  text: string;
  value: string | null;
  search: (text: string, signal: AbortSignal) => Promise<LinkOption[]>;
  /** Writes the record into the place that was asked for, wherever the focus is by then. */
  write: (option: LinkOption) => void;
}

function keyOf({ field, row }: LinkPlace): string {
  return JSON.stringify(row === undefined ? [field] : [field, row.table, row.key]);
}

/**
 * The typed links of one form that still wait for a record. Someone who types
 * a name and goes on at once must neither wait for the search nor lose what
 * they typed: the text stays in its field, the answer is written there and
 * touches nothing else. The form asks here before it saves.
 */
export class PendingLinks {
  #links: ReadonlyMap<string, PendingLink> = new Map();
  readonly #searches = new Map<string, AbortController>();
  readonly #listeners = new Set<() => void>();

  readonly subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  /** All of them; a new map after every change. */
  readonly all = (): ReadonlyMap<string, PendingLink> => this.#links;

  get(place: LinkPlace): PendingLink | null {
    return this.#links.get(keyOf(place)) ?? null;
  }

  hasRow(table: string, key: string): boolean {
    return [...this.#links.values()].some(
      ({ place }) => place.row?.table === table && place.row.key === key,
    );
  }

  /** Searches for a typed text and writes the record it can only mean. */
  ask(place: LinkPlace, { text, value, search, write }: LinkQuestion): void {
    const key = keyOf(place);
    this.#searches.get(key)?.abort();
    const controller = new AbortController();
    this.#searches.set(key, controller);
    this.#set(key, { place, text, value, state: "searching" });
    const settle = (state: PendingLinkState): void => {
      this.#searches.delete(key);
      this.#set(key, { place, text, value, state });
    };
    search(text, controller.signal).then(
      (options) => {
        if (controller.signal.aborted) return;
        const match = onlyMatch(options, text);
        if (match === undefined) {
          settle(options.length === 0 ? "none" : "several");
          return;
        }
        write(match);
        this.cancel(place);
      },
      () => {
        if (!controller.signal.aborted) settle("failed");
      },
    );
  }

  /** Keeps a text that is known to match nothing. */
  refuse(place: LinkPlace, text: string, value: string | null): void {
    this.cancel(place);
    this.#set(keyOf(place), { place, text, value, state: "none" });
  }

  /** Forgets the text; an answer that is still on its way writes nothing. */
  cancel(place: LinkPlace): void {
    const key = keyOf(place);
    this.#searches.get(key)?.abort();
    this.#searches.delete(key);
    if (!this.#links.has(key)) return;
    const rest = new Map(this.#links);
    rest.delete(key);
    this.#publish(rest);
  }

  cancelAll(): void {
    for (const { place } of [...this.#links.values()]) this.cancel(place);
  }

  /** Waits for the searches; `true` when no typed text is left over. */
  async settled(): Promise<boolean> {
    while (this.#searches.size > 0) {
      await new Promise<void>((resolve) => {
        const stop = this.subscribe(() => {
          stop();
          resolve();
        });
      });
    }
    return this.#links.size === 0;
  }

  #set(key: string, link: PendingLink): void {
    this.#publish(new Map(this.#links).set(key, link));
  }

  #publish(links: ReadonlyMap<string, PendingLink>): void {
    this.#links = links;
    for (const listener of [...this.#listeners]) listener();
  }
}

/** What is wrong with a typed link, or `null` while it may still find its record. */
export function linkProblem(
  t: (key: string, args?: Record<string, unknown>) => string,
  { state, text }: PendingLink,
): string | null {
  return state === "searching" ? null : t(`ui.link.pending_${state}`, { text });
}
