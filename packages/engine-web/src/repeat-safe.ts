/**
 * Writes that may be repeated (issue #421). When an answer gets lost, nobody
 * knows whether the write took effect. The API stores the answer to a write
 * that carries an `Idempotency-Key`: sent again with the same key and content
 * it gets that answer, and with the same key and other content it is refused.
 * So one key per thing somebody wants done is enough to never do it twice.
 */
import { ApiError, newIdempotencyKey } from "./api-client.js";

/** Whether an error leaves open if the write took effect: no answer, or a server in trouble. */
export function isOutcomeUnknown(caught: unknown): boolean {
  if (caught instanceof ApiError) return caught.status >= 500;
  // What `fetch` rejects with, also when the connection breaks inside the answer.
  return caught instanceof TypeError || (caught instanceof Error && caught.name === "AbortError");
}

/** A 409 for two writes at the same moment: this one was undone, and may be sent again. */
export function isRetryableConflict(caught: unknown): boolean {
  return caught instanceof ApiError && caught.status === 409 && caught.details?.retryable === true;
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
