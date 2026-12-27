/**
 * Writes that may be repeated (issue #421). When an answer gets lost, nobody
 * knows whether the write took effect. The API stores the answer to a write
 * that carries an `Idempotency-Key`: sent again with the same key and content
 * it gets that answer, and with the same key and other content it is refused.
 * So one key per thing somebody wants done is enough to never do it twice.
 */
import { ApiError, newIdempotencyKey } from "./api-client.js";

/** Whether an error leaves open if the write took effect: no answer that makes sense, or a server in trouble. */
export function isOutcomeUnknown(caught: unknown): boolean {
  return !(caught instanceof ApiError) || caught.status >= 500;
}

/**
 * Whether there was no word from the API itself: the connection broke, or a
 * gateway gave up waiting. Its own 500 and 503 say that nothing was done.
 */
export function isAnswerMissing(caught: unknown): boolean {
  if (!isOutcomeUnknown(caught)) return false;
  return !(caught instanceof ApiError) || (caught.status !== 500 && caught.status !== 503);
}

/** A 409 for two writes at the same moment: this one was undone, and may be sent again. */
export function isRetryableConflict(caught: unknown): boolean {
  return caught instanceof ApiError && caught.status === 409 && caught.details?.retryable === true;
}

/** A 409 because the record is no longer the one the change was made to. */
export function isVersionConflict(caught: unknown): boolean {
  return (
    caught instanceof ApiError &&
    caught.status === 409 &&
    caught.fieldErrors.length === 0 &&
    !isRetryableConflict(caught)
  );
}

/** The API's word that the key already did something else. */
function isKeyUsed(caught: unknown): boolean {
  return (
    caught instanceof ApiError &&
    caught.status === 422 &&
    caught.fieldErrors.some((item) => item.field === "Idempotency-Key")
  );
}

export interface RepeatSafeAnswer<Content, Answer> {
  answer: Answer;
  /** What the answer belongs to, if an earlier attempt with other content had gone through. */
  earlier: Content | null;
}

/** One thing somebody wants done once, however often and with whatever changes it is sent. */
export class RepeatSafeWrite<Content, Answer> {
  private key = newIdempotencyKey();
  /** What was sent without a clear answer; at most one of these took effect. */
  private unanswered: Content[] = [];

  /** `send` must make the same request of the same content and key every time. */
  constructor(private readonly send: (content: Content, key: string) => Promise<Answer>) {}

  async run(content: Content): Promise<RepeatSafeAnswer<Content, Answer>> {
    try {
      return this.done(await this.send(content, this.key), null);
    } catch (caught) {
      if (isOutcomeUnknown(caught)) this.unanswered.push(content);
      if (!isKeyUsed(caught)) throw caught;
      return await this.findEarlier(caught);
    }
  }

  /** The next content is something else that somebody wants done. */
  forget(): void {
    this.key = newIdempotencyKey();
    this.unanswered = [];
  }

  private async findEarlier(refused: unknown): Promise<RepeatSafeAnswer<Content, Answer>> {
    for (const content of this.unanswered) {
      try {
        return this.done(await this.send(content, this.key), content);
      } catch (caught) {
        if (!isKeyUsed(caught)) throw caught;
      }
    }
    throw refused;
  }

  private done(answer: Answer, earlier: Content | null): RepeatSafeAnswer<Content, Answer> {
    this.forget();
    return { answer, earlier };
  }
}

interface StoredRecord {
  version?: unknown;
  modified_by?: unknown;
}

/**
 * Changes to one record. They carry no key: a repeated one is refused,
 * because the first has moved the record's version. So after a lost answer a
 * refusal is looked at: if the next version is this user's own, it was the
 * change that got lost, and the new one goes on top of it.
 */
export class RepeatSafeUpdate<Content, Stored extends StoredRecord> {
  /** The version the last change without an answer was made to. */
  private unanswered: number | null = null;
  /** A version found to be this user's own lost change. */
  private own: number | null = null;

  constructor(
    private readonly send: (content: Content, version: number) => Promise<Stored>,
    private readonly read: () => Promise<Stored>,
    private readonly userId: string | null,
  ) {}

  async run(content: Content, version: number): Promise<Stored> {
    try {
      const saved = await this.send(content, version);
      this.forget();
      return saved;
    } catch (caught) {
      if (isOutcomeUnknown(caught)) this.unanswered = version;
      if (this.unanswered === null || !isVersionConflict(caught)) throw caught;
      const stored = await this.read();
      const next = stored.version;
      if (typeof next !== "number" || next <= version || !this.isOwn(stored)) throw caught;
      this.own = next;
      return await this.run(content, next);
    }
  }

  /** Whether a stored record is the result of a change that got no answer. */
  isOwn(stored: StoredRecord): boolean {
    if (this.unanswered === null || stored.modified_by !== this.userId) return false;
    return stored.version === this.unanswered + 1 || stored.version === this.own;
  }

  forget(): void {
    this.unanswered = null;
    this.own = null;
  }
}
