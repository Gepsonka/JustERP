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

/** Whether the API never got to look at the write: it is about the session or the number of requests. */
function isTurnedAway(caught: unknown): boolean {
  return caught instanceof ApiError && [401, 408, 429].includes(caught.status);
}

/** The API's word that the key already did something else. */
function isKeyUsed(caught: unknown): boolean {
  return (
    caught instanceof ApiError &&
    caught.status === 422 &&
    caught.fieldErrors.some((item) => item.field === "Idempotency-Key")
  );
}

/**
 * A repeated write failed too, in a way that says nothing about the attempt
 * before it (a 503, say): that one may still have gone through.
 */
export class StillUnanswered extends Error {
  constructor(cause: unknown) {
    super("The outcome of an earlier attempt is not known", { cause });
    this.name = "StillUnanswered";
  }
}

/**
 * A repeated write had gone through, but the user may no longer see its record:
 * a refusal, which says nothing but that (issue #538).
 */
export class WentThroughOutOfSight<Content> extends ApiError {
  constructor(
    refusal: ApiError,
    /** What went through. */
    readonly sent: Content,
  ) {
    super(refusal.status, refusal.message, refusal);
    this.name = "WentThroughOutOfSight";
  }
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
  private open = false;

  /** `send` must make the same request of the same content and key every time. */
  constructor(private readonly send: (content: Content, key: string) => Promise<Answer>) {}

  /** Something was sent, and nobody knows whether it took effect. */
  get isOpen(): boolean {
    return this.open;
  }

  /** What was sent last without an answer. */
  get waiting(): Content | null {
    return this.open ? (this.unanswered.at(-1) ?? null) : null;
  }

  /** Every failure that leaves the outcome open is one that {@link isAnswerMissing} knows. */
  async run(content: Content): Promise<RepeatSafeAnswer<Content, Answer>> {
    try {
      return { answer: this.done(await this.attempt(content)), earlier: null };
    } catch (caught) {
      if (!isKeyUsed(caught)) throw caught;
      const { answer, sent } = await this.settle();
      return { answer, earlier: sent };
    }
  }

  /** The next content is something else that somebody wants done. */
  forget(): void {
    this.key = newIdempotencyKey();
    this.unanswered = [];
    this.open = false;
  }

  private async attempt(content: Content): Promise<Answer> {
    try {
      return await this.send(content, this.key);
    } catch (caught) {
      if (isKeyUsed(caught)) throw caught;
      if (isOutcomeUnknown(caught)) this.unanswered.push(content);
      if (isAnswerMissing(caught)) {
        this.open = true;
        throw caught;
      }
      const saysNothing =
        isOutcomeUnknown(caught) || isRetryableConflict(caught) || isTurnedAway(caught);
      if (this.open && saysNothing) throw new StillUnanswered(caught);
      this.open = false;
      if (caught instanceof ApiError && caught.details?.went_through === true) {
        // The key stays: whatever is sent next, this is not done a second time.
        throw new WentThroughOutOfSight(caught, content);
      }
      // The key was free, so nothing had been done with it.
      throw caught;
    }
  }

  /**
   * Finds out what became of an unanswered attempt, for somebody who can send
   * nothing new any more. If none had gone through, the last one is made now;
   * an error is the API's answer to that.
   */
  async settle(): Promise<{ answer: Answer; sent: Content }> {
    let refused: unknown = new Error("Nothing was sent that waits for an answer");
    for (const sent of [...this.unanswered].reverse()) {
      try {
        return { answer: this.done(await this.attempt(sent)), sent };
      } catch (caught) {
        if (!isKeyUsed(caught)) throw caught;
        refused = caught;
      }
    }
    this.open = false;
    throw refused;
  }

  private done(answer: Answer): Answer {
    this.forget();
    return answer;
  }
}

interface Change<Content> {
  content: Content;
  version: number;
}

/** The caller of an update knows its content only. */
function withoutVersion(caught: unknown): never {
  if (!(caught instanceof WentThroughOutOfSight)) throw caught;
  throw new WentThroughOutOfSight(caught, (caught.sent as Change<unknown>).content);
}

/**
 * Changes to one record, each made to a version of it. After a lost answer the
 * API tells whether that change went through. If so, the next one goes on top
 * of the version it made; if not, only somebody else can have moved the
 * record, and the refusal stands.
 */
export class RepeatSafeUpdate<Content, Stored extends { version?: unknown }> {
  private readonly write: RepeatSafeWrite<Change<Content>, Stored>;
  /** What this user's own change made of the record, when only the answer to it was found later. */
  private ownVersion = 0;

  /** `send` must make the same request of the same content, version and key every time. */
  constructor(send: (content: Content, version: number, key: string) => Promise<Stored>) {
    this.write = new RepeatSafeWrite(({ content, version }, key) => send(content, version, key));
  }

  /** A change was sent, and nobody knows whether it took effect. */
  get isOpen(): boolean {
    return this.write.isOpen;
  }

  /** What was sent last without an answer. */
  get waiting(): Content | null {
    return this.write.waiting?.content ?? null;
  }

  /** {@link RepeatSafeWrite.settle}: the stored record, and the change that made it. */
  async settle(): Promise<{ stored: Stored; sent: Content }> {
    const { answer, sent } = await this.write.settle().catch(withoutVersion);
    this.ownVersion = Number(answer.version);
    return { stored: answer, sent: sent.content };
  }

  /**
   * `version` is what the caller has seen; it may not know of its own change yet.
   *
   * `onFound` hears of an earlier change that turns out to be stored, before
   * anything goes on top of it: that may be refused, and the earlier one stays.
   * It returns what is left to send, or `null` for nothing.
   */
  async run(
    content: Content,
    version: number,
    onFound: (stored: Stored, sent: Content) => Content | null = () => content,
  ): Promise<Stored> {
    const base = Math.max(version, this.ownVersion);
    const { answer, earlier } = await this.write
      .run({ content, version: base })
      .catch(withoutVersion);
    if (earlier === null) return answer;
    this.ownVersion = Number(answer.version);
    const rest = onFound(answer, earlier.content);
    return rest === null ? answer : await this.run(rest, version, onFound);
  }

  /** The caller has taken over the record as it is stored. */
  forget(): void {
    this.write.forget();
    this.ownVersion = 0;
  }
}
