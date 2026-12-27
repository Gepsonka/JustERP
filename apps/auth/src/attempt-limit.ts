/**
 * Counting attempts in the identity database, shared by every replica.
 *
 * BetterAuth's own limiter counts each request before anything is known about
 * it, by client address alone. This one is called from an endpoint, so what is
 * counted, and for whom, can depend on the outcome. It uses the same table;
 * expired rows go with BetterAuth's clean-up or with the one below.
 */
import type { DBAdapter } from "better-auth/types";

/** At most `max` attempts within `window` seconds of the first one. */
export interface AttemptRule {
  window: number;
  max: number;
}

interface Row {
  count: number;
  lastRequest: number;
}

const MODEL = "rateLimit";

/** Another replica may change the row between two steps; more often than this it does not. */
const MAX_TRIES = 10;

export class AttemptLimit {
  readonly #adapter: DBAdapter;
  readonly #rule: AttemptRule;

  constructor(adapter: DBAdapter, rule: AttemptRule) {
    this.#adapter = adapter;
    this.#rule = rule;
  }

  /** Seconds to wait when the attempts of `key` are used up, else null. Counts nothing. */
  async wait(key: string): Promise<number | null> {
    const row = await this.#read(key);
    return row === null || row.count < this.#rule.max ? null : this.#secondsLeft(row);
  }

  /** Count one attempt of `key`. Seconds to wait when it was one too many, else null. */
  async count(key: string): Promise<number | null> {
    for (let attempt = 0; attempt < MAX_TRIES; attempt += 1) {
      const row = await this.#read(key);
      if (row === null) {
        if (await this.#start(key)) return null;
      } else if (this.#secondsLeft(row) === null) {
        if (await this.#restart(key, row)) return null;
      } else if (row.count >= this.#rule.max) {
        return this.#secondsLeft(row);
      } else if (await this.#add(key, row)) {
        return null;
      }
    }
    throw new Error("the attempts could not be counted");
  }

  async #read(key: string): Promise<Row | null> {
    // Postgres hands a bigint over as text.
    const row = await this.#adapter.findOne<{ count: number; lastRequest: number | string }>({
      model: MODEL,
      where: [{ field: "key", value: key }],
    });
    return row === null ? null : { count: row.count, lastRequest: Number(row.lastRequest) };
  }

  #secondsLeft(row: Row): number | null {
    const left = Math.ceil((row.lastRequest + this.#rule.window * 1000 - Date.now()) / 1000);
    return left > 0 ? left : null;
  }

  async #start(key: string): Promise<boolean> {
    try {
      await this.#adapter.create({
        model: MODEL,
        data: { key, count: 1, lastRequest: Date.now() },
      });
      return true;
    } catch (error) {
      // Another request made the row first. Anything else is a real error.
      if ((await this.#read(key)) === null) throw error;
      return false;
    }
  }

  async #restart(key: string, row: Row): Promise<boolean> {
    const now = Date.now();
    const restarted = await this.#adapter.incrementOne({
      model: MODEL,
      where: [
        { field: "key", value: key },
        { field: "lastRequest", value: row.lastRequest },
      ],
      increment: {},
      set: { count: 1, lastRequest: now },
    });
    if (restarted === null) return false;
    await this.#adapter.deleteMany({
      model: MODEL,
      where: [{ field: "lastRequest", operator: "lt", value: now - this.#rule.window * 1000 }],
    });
    return true;
  }

  async #add(key: string, row: Row): Promise<boolean> {
    const added = await this.#adapter.incrementOne({
      model: MODEL,
      where: [
        { field: "key", value: key },
        { field: "lastRequest", value: row.lastRequest },
        { field: "count", operator: "lt", value: this.#rule.max },
      ],
      increment: { count: 1 },
    });
    return added !== null;
  }
}
