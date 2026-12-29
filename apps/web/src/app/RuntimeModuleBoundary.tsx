import { frontendRegistry, useI18n, type FrontendModule } from "@justerp/engine";
import { Button, ErrorBoundary, toast } from "@justerp/ui";
import type { ComponentType, JSX, ReactNode } from "react";
import { crashedModules } from "../engine/crashedModules.js";
import { reportError } from "./reportError.js";

/**
 * Render-time isolation for one runtime frontend module (issue #67).
 *
 * Load-time isolation lives in the loader (`loadRuntimeModules` refuses
 * bad bundles before executing them); this boundary covers the rest: a
 * route or slot component of a *loaded* runtime module that throws
 * unmounts to a visible fallback, unregisters the module so its other
 * contributions vanish too, and logs the reason — the shell and every
 * other module keep working.
 */
export function RuntimeModuleBoundary({
  module,
  children,
}: {
  module: string;
  children: ReactNode;
}): JSX.Element {
  return (
    <ErrorBoundary
      name={`runtime-module:${module}`}
      resetKeys={[module]}
      onError={(error) => {
        // Recorded first: unregistering takes the module's pages away at once. Once only: when
        // two parts crash together, the second finds no pages left to record.
        if (!crashedModules.has(module)) {
          crashedModules.set(module, frontendRegistry.getRoutePaths(module));
        }
        frontendRegistry.unregisterModule(module);
        reportError(error, { boundary: `runtime-module:${module}` });
        toast.error(<ModuleMessage id="shell.module.crashed_toast" values={{ module }} />);
      }}
      fallback={({ error }) => <RuntimeModuleFallback module={module} error={error} />}
    >
      {children}
    </ErrorBoundary>
  );
}

/** A toast's text, in the reader's language also when that arrives after the toast does. */
export function ModuleMessage({
  id,
  values,
}: {
  id: string;
  values: Record<string, string>;
}): string {
  const { t } = useI18n();
  return t(id, values);
}

/** Visible fallback: the module disabled itself, never the shell. */
export function RuntimeModuleFallback({
  module,
  error,
  missing,
}: {
  module: string;
  error: Error;
  /** The modules it depends on that are not installed: why it did not load. */
  missing?: readonly string[] | undefined;
}): JSX.Element {
  const { t } = useI18n();
  return (
    <div role="alert" className="mx-auto flex w-full max-w-md flex-col items-start gap-3 p-6">
      <p className="text-lg font-semibold">{t("shell.module.failed")}</p>
      <p className="text-sm text-muted-foreground">
        {missing === undefined
          ? t("shell.module.failed_hint", { module })
          : t("shell.module.missing_hint", { module, missing: missing.join(", ") })}
      </p>
      <Button type="button" onClick={() => window.location.reload()}>
        {t("error.route.reload")}
      </Button>
      {import.meta.env.DEV ? (
        <details className="w-full text-xs">
          <summary className="cursor-pointer text-muted-foreground">
            {t("shell.module.details")}
          </summary>
          <pre className="mt-2 max-h-40 overflow-auto rounded-md bg-muted p-2 font-mono break-all whitespace-pre-wrap">
            {error.message}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

/** One component behind the module's boundary (display name kept for React DevTools). */
function withBoundary(
  module: string,
  component: ComponentType<Record<string, unknown>>,
): ComponentType<Record<string, unknown>> {
  function Wrapped(props: Record<string, unknown>): JSX.Element {
    const Component = component;
    return (
      <RuntimeModuleBoundary module={module}>
        <Component {...props} />
      </RuntimeModuleBoundary>
    );
  }
  Wrapped.displayName = `RuntimeModule(${module})`;
  return Wrapped;
}

/**
 * Wrap a verified runtime module's render surfaces in
 * {@link RuntimeModuleBoundary}. Routes and slot components render
 * inside a boundary naming the module; widgets already render inside
 * per-field boundaries.
 */
export function wrapRuntimeModule(mod: FrontendModule): FrontendModule {
  const wrapped: FrontendModule = { ...mod };
  if (mod.routes !== undefined) {
    wrapped.routes = mod.routes.map((route) => ({
      ...route,
      component: withBoundary(mod.name, route.component),
    }));
  }
  if (mod.slots !== undefined) {
    const slots: Record<string, unknown> = {};
    for (const [name, value] of Object.entries(mod.slots)) {
      const multiple = Array.isArray(value);
      const components = (multiple ? value : [value]) as ComponentType<Record<string, unknown>>[];
      const wrappedComponents = components.map((component) => withBoundary(mod.name, component));
      slots[name] = multiple ? wrappedComponents : wrappedComponents[0];
    }
    wrapped.slots = slots as FrontendModule["slots"];
  }
  return wrapped;
}
