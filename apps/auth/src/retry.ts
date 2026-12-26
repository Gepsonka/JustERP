/** Asking another service again when no answer came, within a limit. */
import { setTimeout as sleep } from "node:timers/promises";

export interface RetryLimits {
  /** How long one attempt may take. */
  attemptMs: number;
  /** No attempt starts or runs after this long. */
  totalMs: number;
  /** The wait between two attempts. */
  pauseMs: number;
}

/**
 * `fetch`, repeated while no answer comes: a lost name lookup, or a service
 * that is just restarting. Any HTTP answer ends it, errors included. Only for
 * requests that may arrive twice.
 */
export async function fetchWithRetry(
  fetchImpl: typeof fetch,
  url: string,
  init: RequestInit,
  limits: RetryLimits,
): Promise<Response> {
  const deadline = performance.now() + limits.totalMs;
  for (;;) {
    const left = Math.max(1, Math.ceil(deadline - performance.now()));
    try {
      return await fetchImpl(url, {
        ...init,
        signal: AbortSignal.timeout(Math.min(limits.attemptMs, left)),
      });
    } catch (error) {
      if (performance.now() + limits.pauseMs >= deadline) throw error;
      await sleep(limits.pauseMs);
    }
  }
}
