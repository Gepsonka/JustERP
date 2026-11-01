/**
 * Reusable React error boundary (issue 183).
 *
 * One failing panel or field widget must never unmount the page: wrap
 * every self-contained section (activity panel, chart cards, link widget
 * popovers, the Customize dialog, each form field widget) in an
 * `ErrorBoundary` so a render throw degrades to a themed fallback card
 * with a Retry affordance instead of a blank page.
 */
import * as React from "react";
import { TriangleAlert } from "lucide-react";
import { englishCatalog, formatMessage, useI18nOptional } from "@justerp/engine";
import { Button } from "./ui/button.js";
import { Card, CardContent } from "./ui/card.js";
import { cn } from "../cn.js";

/** True in dev/test builds; never show a raw stack trace in production. */
function isDev(): boolean {
  try {
    return import.meta.env.DEV === true;
  } catch {
    return false;
  }
}

/**
 * Chunk/dynamic-import failures have their own copy: the module never
 * arrived, so Retry re-imports instead of re-rendering the same tree.
 */
export function isChunkLoadError(error: unknown): boolean {
  const message =
    error instanceof Error
      ? `${error.name}: ${error.message}`
      : typeof error === "string"
        ? error
        : "";
  return /ChunkLoadError|Loading chunk|dynamically imported module|Failed to fetch dynamically|Importing a module script failed|Unable to preload CSS/i.test(
    message,
  );
}

export interface ErrorBoundaryFallbackProps {
  /** The render error that tripped the boundary. */
  error: Error;
  /** Clears the error and re-renders the children. */
  reset: () => void;
  /** Boundary name for logging; never rendered. */
  name?: string;
  /** React component stack, when captured; shown in dev details only. */
  componentStack?: string | null;
  /**
   * Show the collapsed technical details. Defaults to `import.meta.env.DEV`:
   * details are for developers, never for production users. Tests simulate
   * production with `showDetails={false}`.
   */
  showDetails?: boolean;
}

/**
 * Themed default fallback: a card with `role="alert"`, a one-line summary,
 * a Retry button, and collapsed technical details in development only.
 * Production never sees a raw stack trace.
 */
/**
 * Translate a boundary key with the provider when mounted, else the
 * static English source catalog (issue 254): fallbacks also render
 * above a crashed provider, where no context exists. No hard-coded
 * user-visible English — the strings come from the kernel catalog.
 */
function useBoundaryText(): (key: string) => string {
  const i18n = useI18nOptional();
  return (key: string) => {
    if (i18n !== null) return i18n.t(key);
    const pattern = englishCatalog[key];
    if (pattern === undefined) return key;
    try {
      return formatMessage(pattern, "en");
    } catch {
      return pattern;
    }
  };
}

export function DefaultErrorFallback({
  error,
  reset,
  name,
  componentStack,
  showDetails = isDev(),
}: ErrorBoundaryFallbackProps): React.JSX.Element {
  const chunk = isChunkLoadError(error);
  const t = useBoundaryText();
  return (
    <Card className={cn("my-2")}>
      <CardContent role="alert" className="flex flex-col items-start gap-2 py-6">
        <p className="flex items-center gap-2 text-sm font-medium">
          <TriangleAlert className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          {chunk ? t("error.boundary.chunk_title") : t("error.boundary.section_title")}
        </p>
        {chunk ? (
          <p className="text-sm text-muted-foreground">{t("error.boundary.chunk_hint")}</p>
        ) : null}
        <Button type="button" variant="outline" size="sm" onClick={reset}>
          {t("error.boundary.retry")}
        </Button>
        {showDetails ? (
          <details className="w-full text-xs">
            <summary className="cursor-pointer text-muted-foreground">
              {t("error.boundary.details")}
              {name !== undefined ? ` (${name})` : ""}
            </summary>
            <pre className="mt-2 max-h-40 overflow-auto rounded-md bg-muted p-2 font-mono break-all whitespace-pre-wrap">
              {error.message}
              {componentStack !== undefined && componentStack !== null ? `\n${componentStack}` : ""}
            </pre>
          </details>
        ) : null}
      </CardContent>
    </Card>
  );
}

export interface ErrorBoundaryProps {
  children: React.ReactNode;
  /**
   * Render-prop fallback receiving `{ error, reset }`. Defaults to
   * `DefaultErrorFallback`. Keep fallbacks small and self-contained: they
   * render in place of the crashed subtree and must never throw.
   */
  fallback?: (props: ErrorBoundaryFallbackProps) => React.ReactNode;
  /**
   * Changing any entry resets the boundary (re-mounts the children).
   * Pass the pathname so navigation out of a crashed route recovers.
   */
  resetKeys?: readonly unknown[];
  /** Logging hook (the app wires its reporter here). Defaults to console in dev. */
  onError?: (error: Error, info: React.ErrorInfo) => void;
  /** Boundary name for logging only; never user data. */
  name?: string;
}

interface ErrorBoundaryState {
  error: Error | null;
  componentStack: string | null;
}

function resetKeysChanged(
  previous: readonly unknown[] | undefined,
  next: readonly unknown[] | undefined,
): boolean {
  if (previous === undefined || next === undefined) return false;
  if (previous.length !== next.length) return true;
  return previous.some((value, index) => !Object.is(value, next[index]));
}

/**
 * Class-component boundary (function components cannot catch render
 * errors). Catches throws anywhere in the child tree during render,
 * effects and lifecycle; event-handler and async errors still need
 * explicit handling at the call site.
 */
export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  override state: ErrorBoundaryState = { error: null, componentStack: null };

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryState> {
    return { error };
  }

  override componentDidCatch(error: Error, info: React.ErrorInfo): void {
    this.setState({ componentStack: info.componentStack ?? null });
    if (this.props.onError !== undefined) {
      this.props.onError(error, info);
    } else if (isDev()) {
      console.error(
        `[ErrorBoundary${this.props.name !== undefined ? `:${this.props.name}` : ""}]`,
        error,
        info.componentStack,
      );
    }
  }

  override componentDidUpdate(previousProps: ErrorBoundaryProps): void {
    if (
      this.state.error !== null &&
      resetKeysChanged(previousProps.resetKeys, this.props.resetKeys)
    ) {
      this.setState({ error: null, componentStack: null });
    }
  }

  private handleReset = (): void => {
    this.setState({ error: null, componentStack: null });
  };

  override render(): React.ReactNode {
    if (this.state.error !== null) {
      const renderFallback =
        this.props.fallback ?? ((props) => <DefaultErrorFallback {...props} />);
      return renderFallback({
        error: this.state.error,
        reset: this.handleReset,
        name: this.props.name,
        componentStack: this.state.componentStack,
      });
    }
    return this.props.children;
  }
}
