/**
 * Single error-logging funnel for the web app (issue 183).
 *
 * Boundaries and query error paths report here: `console.error` in
 * development, and a hook point (`setErrorReporter`) where the future
 * error-reporting service plugs in. The context is deliberately narrow —
 * route, entity and boundary name only. Request bodies, tokens and user
 * data are never forwarded, even if a caller passes them.
 */

export interface ErrorReportContext {
  /** Route pathname where the error surfaced (no search params). */
  route?: string;
  /** Entity key (`crm.Customer`), never a document payload. */
  entity?: string;
  /** Boundary name (`activity-panel`, `field:status`, …). */
  boundary?: string;
}

export type ErrorReporter = (error: unknown, context: ErrorReportContext) => void;

let reporter: ErrorReporter | null = null;

/** Plug in the future error-reporting service (production hook point). */
export function setErrorReporter(next: ErrorReporter | null): void {
  reporter = next;
}

/** Allow-list: anything else (tokens, bodies, user data) is dropped. */
const ALLOWED_CONTEXT_KEYS: ReadonlySet<string> = new Set(["route", "entity", "boundary"]);

/**
 * Keep only the safe, known context keys. A caller that passes
 * `{ Authorization, token, body, … }` gets those keys silently dropped —
 * the reporter never sees credentials or payloads.
 */
export function sanitizeErrorContext(raw: Record<string, unknown> | undefined): ErrorReportContext {
  const context: ErrorReportContext = {};
  if (raw === undefined) return context;
  for (const [key, value] of Object.entries(raw)) {
    if (ALLOWED_CONTEXT_KEYS.has(key) && typeof value === "string" && value !== "") {
      (context as Record<string, string>)[key] = value;
    }
  }
  return context;
}

/** Log one error through the funnel. Never throws. */
export function reportError(error: unknown, rawContext?: Record<string, unknown>): void {
  const context = sanitizeErrorContext(rawContext);
  try {
    if (import.meta.env.DEV) {
      console.error("[JustERP]", context, error);
    }
    reporter?.(error, context);
  } catch {
    // Logging must never break the page it is trying to save.
  }
}
