/**
 * Retryable lazy imports (issue 183).
 *
 * A bare `React.lazy` caches a rejected import: once a chunk request
 * fails, resetting an error boundary replays the same rejection and
 * Retry can never succeed. `lazyWithRetry` wraps the loader so a fresh
 * `React.lazy` (a fresh import) is created per attempt, and pairs it
 * with an error boundary whose fallback names the failure ("Could not
 * load this part of the app.") and whose Retry re-imports.
 */
import * as React from "react";
import { ErrorBoundary, isChunkLoadError } from "./error-boundary.js";
import { Button } from "./ui/button.js";
import { Card, CardContent } from "./ui/card.js";
import { Skeleton } from "./ui/skeleton.js";

export { isChunkLoadError };

export interface LazyWithRetryOptions {
  /** Internal loader retries before the boundary trips (default 2). */
  retries?: number;
  /** Suspense placeholder while the chunk loads. */
  fallback?: React.ReactNode;
}

/**
 * Test-only failure injection (issue 183): when the dev-build page URL
 * carries `?throwChunk`, the dynamic import rejects with a chunk-shaped
 * error instead of loading. Production builds ignore the parameter.
 * Every loader invocation is also counted on
 * `window.__JUSTERP_CHUNK_ATTEMPTS__` (dev only) so specs can prove Retry
 * re-imports instead of replaying a cached rejection.
 */
function devChunkFailureArmed(): boolean {
  try {
    if (!import.meta.env.DEV || typeof window === "undefined") return false;
    return new URLSearchParams(window.location.search).has("throwChunk");
  } catch {
    return false;
  }
}

function recordChunkAttempt(): void {
  try {
    if (!import.meta.env.DEV || typeof window === "undefined") return;
    const scope = window as unknown as Record<string, unknown>;
    const previous = scope["__JUSTERP_CHUNK_ATTEMPTS__"];
    scope["__JUSTERP_CHUNK_ATTEMPTS__"] = (typeof previous === "number" ? previous : 0) + 1;
  } catch {
    // Telemetry must never break the page it observes.
  }
}

function loadWithRetries<P extends object>(
  loader: () => Promise<{ default: React.ComponentType<P> }>,
  remaining: number,
): Promise<{ default: React.ComponentType<P> }> {
  return loader().catch((error: unknown) => {
    if (remaining > 0) return loadWithRetries(loader, remaining - 1);
    throw error;
  });
}

/**
 * Drop-in replacement for `React.lazy` with a chunk-aware boundary.
 * Usage stays identical: `const LazyCard = lazyWithRetry(() => import("./Card.js"))`
 * then `<LazyCard {...props} />` wherever the old lazy component went.
 */
export function lazyWithRetry<P extends object>(
  loader: () => Promise<{ default: React.ComponentType<P> }>,
  options?: LazyWithRetryOptions,
): React.ComponentType<P> {
  const retries = options?.retries ?? 2;
  const suspenseFallback = options?.fallback ?? <Skeleton className="h-80 w-full" />;

  function InnerLoader(props: P): React.JSX.Element {
    const Lazy = React.useMemo(
      () =>
        React.lazy(() => {
          recordChunkAttempt();
          if (devChunkFailureArmed()) {
            return Promise.reject(
              new Error(
                "Failed to fetch dynamically imported module: forced failure (?throwChunk, dev only).",
              ),
            );
          }
          return loadWithRetries(loader, retries);
        }),
      // Fresh lazy per mount; the parent remounts on every attempt so
      // Retry issues a new dynamic import instead of replaying rejection.
      // eslint-disable-next-line react-hooks/exhaustive-deps
      [],
    );
    return (
      <React.Suspense fallback={suspenseFallback}>
        <Lazy {...props} />
      </React.Suspense>
    );
  }

  function LazyRetry(props: P): React.JSX.Element {
    const [attempt, setAttempt] = React.useState(0);
    return (
      <ErrorBoundary
        name="lazy-chunk"
        resetKeys={[attempt]}
        fallback={({ error, reset }) => (
          <Card>
            <CardContent role="alert" className="space-y-2 py-6 text-center">
              <p className="text-sm text-muted-foreground">
                {isChunkLoadError(error)
                  ? "Could not load this part of the app."
                  : "Something went wrong in this section."}
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setAttempt((previous) => previous + 1);
                  reset();
                }}
              >
                Retry
              </Button>
            </CardContent>
          </Card>
        )}
      >
        {/* New key per attempt: a brand-new InnerLoader (and React.lazy),
            so Retry re-imports the chunk instead of replaying rejection. */}
        <InnerLoader key={attempt} {...props} />
      </ErrorBoundary>
    );
  }

  return LazyRetry;
}
