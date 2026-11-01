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
import { englishCatalog, formatMessage, useI18n, useI18nOptional } from "@justerp/engine";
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
/**
 * Boundary text with the provider when mounted, else the static English
 * source catalog: the last-resort fallback also renders above a crashed
 * provider, where no context exists (issue 254).
 */
function useFallbackText(): (key: string, args?: Record<string, unknown>) => string {
  const i18n = useI18nOptional();
  if (i18n !== null) return i18n.t;
  return (key: string, args?: Record<string, unknown>) => {
    const pattern = englishCatalog[key];
    if (pattern === undefined) return key;
    try {
      return formatMessage(pattern, "en", args);
    } catch {
      return pattern;
    }
  };
}

/** Localized last-resort fallback (below the provider in the common case). */
function LocalizedAppErrorFallback(props: ErrorBoundaryFallbackProps): JSX.Element {
  const { t } = useI18n();
  return <FallbackBody t={t} {...props} />;
}

/** Static-English last resort (above a crashed provider). */
function StaticAppErrorFallback(props: ErrorBoundaryFallbackProps): JSX.Element {
  const t = useFallbackText();
  return <FallbackBody t={t} {...props} />;
}

function FallbackBody({
  t,
  error,
  name,
}: {
  t: (key: string, args?: Record<string, unknown>) => string;
  error: Error;
  name?: string;
}): JSX.Element {
  const suffix = name !== undefined ? ` (${name})` : "";
  return (
    <div
      role="alert"
      className="mx-auto flex min-h-[50vh] w-full max-w-md flex-col items-start justify-center gap-3 p-6"
    >
      <p className="text-lg font-semibold">{t("error.route.title")}</p>
      <p className="text-sm text-muted-foreground">{t("error.route.body", { suffix })}</p>
      <Button type="button" onClick={() => window.location.reload()}>
        {t("error.route.reload")}
      </Button>
      {import.meta.env.DEV ? (
        <details className="w-full text-xs">
          <summary className="cursor-pointer text-muted-foreground">
            {t("error.boundary.details")}
          </summary>
          <pre className="mt-2 max-h-40 overflow-auto rounded-md bg-muted p-2 font-mono break-all whitespace-pre-wrap">
            {error.message}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

/**
 * Last-resort full-page fallback: localized below the provider, static
 * English above a crashed provider. The whole app crashed, so Retry
 * cannot help — Reload bootstraps from scratch.
 */
export function AppErrorFallback(props: ErrorBoundaryFallbackProps): JSX.Element {
  return (
    <ErrorBoundary
      name="app-fallback"
      fallback={(inner) => <StaticAppErrorFallback {...inner} />}
    >
      <LocalizedAppErrorFallback {...props} />
    </ErrorBoundary>
  );
}
