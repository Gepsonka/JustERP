/**
 * Route- and app-level error boundaries (issue 183).
 *
 * `RouteBoundary` wraps every route element and resets on pathname
 * change, so navigating away from a crashed route recovers the page.
 * The app-level `AppErrorFallback` is the last resort: a full-page card
 * with a Reload action.
 */
import type { JSX } from "react";
import { useLocation } from "react-router-dom";
import { Button, ErrorBoundary, type ErrorBoundaryFallbackProps } from "@justerp/ui";
import { reportError } from "./reportError.js";

export interface RouteBoundaryProps {
  children: React.ReactNode;
  /** Boundary name for logging (for example `route:form-detail`). */
  name: string;
}

/** One boundary per route element; a pathname change clears the error. */
export function RouteBoundary({ children, name }: RouteBoundaryProps): JSX.Element {
  const { pathname } = useLocation();
  return (
    <ErrorBoundary
      name={name}
      resetKeys={[pathname]}
      onError={(error) => reportError(error, { route: pathname, boundary: name })}
    >
      {children}
    </ErrorBoundary>
  );
}

/**
 * Last-resort full-page fallback: the whole app crashed, so Retry cannot
 * help — Reload bootstraps from scratch. Details stay dev-only.
 */
export function AppErrorFallback({ error, name }: ErrorBoundaryFallbackProps): JSX.Element {
  return (
    <div
      role="alert"
      className="mx-auto flex min-h-[50vh] w-full max-w-md flex-col items-start justify-center gap-3 p-6"
    >
      <p className="text-lg font-semibold">Something went wrong.</p>
      <p className="text-sm text-muted-foreground">
        The page hit an unexpected error{name !== undefined ? ` (${name})` : ""}. Reloading usually
        fixes it — your saved data is safe.
      </p>
      <Button type="button" onClick={() => window.location.reload()}>
        Reload
      </Button>
      {import.meta.env.DEV ? (
        <details className="w-full text-xs">
          <summary className="cursor-pointer text-muted-foreground">Technical details</summary>
          <pre className="mt-2 max-h-40 overflow-auto rounded-md bg-muted p-2 font-mono break-all whitespace-pre-wrap">
            {error.message}
          </pre>
        </details>
      ) : null}
    </div>
  );
}
