import { writeLinkLabelCache } from "./link-labels.js";
import type { LinkOption } from "./LinkWidget.js";
import { recordMeant } from "./useLinkSearch.js";

/** Which link of the form: a field, or a column of one row of a table field. */
export interface LinkPlace {
  field: string;
  /** For a cell: the table field and the key of the row, which stays with the row when it moves. */
  row?: { table: string; key: string };
}

/**
 * `searching` until the answer is there. The others need the person: nothing
 * matched, several records did, the only match is something else than what was
 * typed, or the search itself failed.
 */
export type PendingLinkState = "searching" | "none" | "several" | "unlike" | "failed";

/** A search without an answer has failed after this time: a save may be waiting for it. */
export const LINK_ANSWER_MS = 10_000;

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
}

/**
 * The part of the page that holds the value of a link, while it is mounted: a
 * field for itself, a table for the links of all its rows.
 */
export interface LinkOwner {
  /** The id in that place now, `undefined` when the place is gone. */
  read: (place: LinkPlace) => string | null | undefined;
  write: (place: LinkPlace, id: string) => void;
}

/**
 * What came of waiting for the searches: every text became a record, some did
 * not, or a search was taken back, and with it what the waiting was for.
 */
export type LinksOutcome = "found" | "open" | "taken_back";

function keyOf({ field, row }: LinkPlace): string {
  return JSON.stringify(row === undefined ? [field] : [field, row.table, row.key]);
}

/** The field of the form a place belongs to: its own, or the table's. */
export function fieldOf({ field, row }: LinkPlace): string {
  return row?.table ?? field;
}

/** The id a link field holds; an empty one holds `null`. */
export function linkId(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

function isCurrent({ place, value }: PendingLink, owner: LinkOwner): boolean {
  return owner.read(place) === value;
}

/**
 * The typed links of one form that still wait for a record. Someone who types
 * a name and goes on at once must neither wait for the search nor lose what
 * they typed: the text stays in its field, the answer is written there and
 * touches nothing else. The form asks here before it saves.
 *
 * Who may write, and until when, is decided here alone. A text belongs to the
 * value it was typed over: it is dropped as soon as its place holds another
 * one or is gone ({@link dropOutdated}), and before an answer is written the
 * same question is asked again. Values are read and written only through the
 * owner that is mounted ({@link own}), never through a function kept from the
 * time of the search: by then that may hold rows of the past.
 */
export class PendingLinks {
  #links: ReadonlyMap<string, PendingLink> = new Map();
  /** The searches under way, by place, each with what ends it. */
  readonly #searches = new Map<string, () => void>();
  readonly #owners = new Map<string, LinkOwner>();
  readonly #listeners = new Set<() => void>();
  /** Counts what ended the waiting without an answer. */
  #takenBack = 0;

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

  /** Makes `owner` the one for the links of this field; the result ends that. */
  own(field: string, owner: LinkOwner): () => void {
    this.#owners.set(field, owner);
    return () => {
      if (this.#owners.get(field) === owner) this.#owners.delete(field);
    };
  }

  /** Searches for a typed text and writes the record it can only mean. */
  ask(place: LinkPlace, { text, value, search }: LinkQuestion): void {
    this.cancel(place);
    const link: PendingLink = { place, text, value, state: "searching" };
    const controller = new AbortController();
    const { signal } = controller;
    const timer = setTimeout(() => this.#leave(link, "failed"), LINK_ANSWER_MS);
    this.#searches.set(keyOf(place), () => {
      clearTimeout(timer);
      controller.abort();
    });
    this.#set(link);
    search(text, signal).then(
      (options) => {
        if (signal.aborted) return;
        const found = recordMeant(options, text);
        if (typeof found === "string") this.#leave(link, found);
        else this.#found(link, found);
      },
      () => {
        if (!signal.aborted) this.#leave(link, "failed");
      },
    );
  }

  /** Keeps a text that is known to match nothing. */
  refuse(place: LinkPlace, text: string, value: string | null): void {
    this.cancel(place);
    this.#set({ place, text, value, state: "none" });
  }

  /** Forgets the text; an answer that is still on its way writes nothing. */
  cancel(place: LinkPlace): void {
    if (this.#searches.has(keyOf(place))) this.#takenBack += 1;
    this.#remove(place);
  }

  cancelAll(): void {
    for (const { place } of [...this.#links.values()]) this.cancel(place);
  }

  /** Forgets the texts of this field whose place holds something else by now, or is gone. */
  dropOutdated(field: string): void {
    const owner = this.#owners.get(field);
    if (owner === undefined) return;
    for (const link of [...this.#links.values()]) {
      if (fieldOf(link.place) === field && !isCurrent(link, owner)) this.cancel(link.place);
    }
  }

  /** Waits until every search has its answer, or one of them is taken back. */
  async settled(): Promise<LinksOutcome> {
    const before = this.#takenBack;
    while (this.#searches.size > 0 && this.#takenBack === before) {
      await new Promise<void>((resolve) => {
        const stop = this.subscribe(() => {
          stop();
          resolve();
        });
      });
    }
    if (this.#takenBack !== before) return "taken_back";
    return this.#links.size === 0 ? "found" : "open";
  }

  /** Ends the waiting of {@link settled}, and leaves the texts and their searches alone. */
  stopWaiting(): void {
    this.#takenBack += 1;
    this.#publish(this.#links);
  }

  #found(link: PendingLink, option: LinkOption): void {
    const owner = this.#owners.get(fieldOf(link.place));
    if (owner === undefined) {
      // Nothing on the page can take it: the text stays, for the person to see to.
      this.#leave(link, "failed");
    } else if (isCurrent(link, owner)) {
      writeLinkLabelCache(option.id, option.label);
      owner.write(link.place, option.id);
      this.#remove(link.place);
    } else {
      this.cancel(link.place);
    }
  }

  #leave(link: PendingLink, state: PendingLinkState): void {
    this.#stopSearch(link.place);
    this.#set({ ...link, state });
  }

  #stopSearch(place: LinkPlace): void {
    this.#searches.get(keyOf(place))?.();
    this.#searches.delete(keyOf(place));
  }

  #set(link: PendingLink): void {
    this.#publish(new Map(this.#links).set(keyOf(link.place), link));
  }

  #remove(place: LinkPlace): void {
    this.#stopSearch(place);
    const key = keyOf(place);
    if (!this.#links.has(key)) return;
    const rest = new Map(this.#links);
    rest.delete(key);
    this.#publish(rest);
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
