import {
  featureKeys,
  frontendModulesKeys,
  frontendRegistry,
  loadRuntimeModules,
  navigationKeys,
  useSessionStore,
  type BundledModuleVersion,
  type FrontendModulesResponse,
  type RuntimeModuleFailure,
  type RuntimeModuleInfo,
} from "@justerp/engine";
import { toast } from "@justerp/ui";
import { useIsFetching, useQuery, type Query } from "@tanstack/react-query";
import { createElement, useEffect, useMemo, useRef } from "react";
import { getApi } from "../app/api.js";
import { reportError } from "../app/reportError.js";
import { ModuleMessage, wrapRuntimeModule } from "../app/RuntimeModuleBoundary.js";
import { frontendModules, frontendModuleVersions } from "../modules/index.js";
import { SHARED_VERSIONS } from "../shared/versions.js";
import { crashedModules } from "./crashedModules.js";

/** A refused module, with the paths that are known to be its pages. */
export interface FailedRuntimeModule extends RuntimeModuleFailure {
  /** Route patterns (React Router's) of the pages of the module. */
  paths: string[];
}

/** What the runtime loader settled on for this tenant and session. */
export interface RuntimeModuleStatus {
  /** Module names successfully registered this session. */
  loaded: string[];
  /** Per-module refusals (visible and logged, never fatal). */
  failures: FailedRuntimeModule[];
  /**
   * True while something that decides which pages there are is on its way: the tenant list and
   * its bundles, or, after a module changed, the menu and the features.
   */
  isLoading: boolean;
  /** The tenant list itself could not be fetched. */
  isError: boolean;
  /** Why the latest fetch of the list failed or could not be read, if it did. */
  listError: Error | null;
}

/**
 * Inject a bundle stylesheet (`<link integrity>` lets the browser verify
 * it) exactly once per URL. Exported for tests.
 */
export function ensureRuntimeStylesheet(href: string, integrity: string): void {
  if (document.querySelector(`link[data-runtime-module][href="${CSS.escape(href)}"]`) !== null) {
    return;
  }
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = href;
  // setAttribute (not the IDL property): jsdom does not reflect
  // `integrity`, and the attribute is what the browser verifies.
  link.setAttribute("integrity", integrity);
  link.crossOrigin = "anonymous";
  link.dataset.runtimeModule = "true";
  document.head.appendChild(link);
}

/** Stylesheet URLs of one bundle entry (same directory as the entry). */
export function runtimeStylesheets(info: RuntimeModuleInfo): { href: string; integrity: string }[] {
  const base = info.entry.slice(0, info.entry.lastIndexOf("/") + 1);
  return info.files
    .filter((file) => file.path.endsWith(".css"))
    .map((file) => ({ href: `${base}${file.path}`, integrity: file.sha384 }));
}

function bundledVersions(): { name: string; version: string }[] {
  const registered = new Set(frontendRegistry.getModuleNames());
  const versions: { name: string; version: string }[] = [];
  for (const mod of frontendModules) {
    if (!registered.has(mod.name)) continue;
    versions.push({ name: mod.name, version: frontendModuleVersions[mod.name] ?? "" });
  }
  return versions;
}

/** What one round of loading settles. */
type LoadedModules = Pick<RuntimeModuleStatus, "loaded" | "failures">;

/** Runtime modules registered so far, by name, with the version that was loaded. */
const runtimeVersions = new Map<string, string>();

/** The end of the round of loading that is under way: rounds never overlap. */
let previousRound: Promise<unknown> = Promise.resolve();

function registeredRuntimeModules(): string[] {
  return [...runtimeVersions.keys()].filter((name) => frontendRegistry.hasModule(name));
}

/** What is registered already: the build's modules, and runtime ones that replace or add to them. */
function registeredVersions(): BundledModuleVersion[] {
  const versions = new Map(bundledVersions().map((mod) => [mod.name, mod.version]));
  for (const name of registeredRuntimeModules()) {
    versions.set(name, runtimeVersions.get(name) as string);
  }
  return [...versions].map(([name, version]) => ({ name, version }));
}

/**
 * The paths of a module's menu entries, and everything below them. An entry at the root claims
 * no more than the root.
 */
function pagePatterns(pages: readonly string[]): string[] {
  return pages.map((page) => {
    const base = page.replace(/\/+$/, "");
    return base === "" ? "/" : `${base}/*`;
  });
}

/** One round: verify, import and register what the list names and is not registered yet. */
async function loadRound(
  response: FrontendModulesResponse,
  signal: AbortSignal,
): Promise<LoadedModules> {
  const { loaded, failures } = await loadRuntimeModules(
    // A module that crashed stays off until a reload, as its message says.
    response.modules.filter((info) => !crashedModules.has(info.module)),
    registeredVersions(),
    response.signing,
    {
      fetchBundleSource: async (info) => {
        const resource = await fetch(info.entry, { signal });
        if (!resource.ok) {
          throw new Error(`bundle ${info.module} answered HTTP ${resource.status}`);
        }
        return new Uint8Array(await resource.arrayBuffer());
      },
      importBundle: async (_info, source) => {
        const url = URL.createObjectURL(
          new Blob([source as Uint8Array<ArrayBuffer>], { type: "text/javascript" }),
        );
        try {
          return (await import(/* @vite-ignore */ url)) as unknown;
        } finally {
          URL.revokeObjectURL(url);
        }
      },
      sharedVersions: SHARED_VERSIONS,
      registry: frontendRegistry,
      wrapModule: wrapRuntimeModule,
    },
  );
  for (const info of loaded) {
    runtimeVersions.set(info.module, info.version);
    for (const { href, integrity } of runtimeStylesheets(info)) {
      ensureRuntimeStylesheet(href, integrity);
    }
  }
  return {
    loaded: registeredRuntimeModules(),
    failures: failures.map((failure) => {
      const info = response.modules.find((item) => item.module === failure.module);
      // Its routes, and for a bundle that lists none, what its menu entries claim.
      return { ...failure, paths: [...(info?.routes ?? []), ...pagePatterns(info?.pages ?? [])] };
    }),
  };
}

/** True for a query that is fetched for the first time, or again because a module changed. */
function isChanging(query: Query): boolean {
  return query.state.data === undefined || query.state.isInvalidated;
}

/**
 * Load the tenant's runtime frontend modules (`ARCHITECTURE.md` §17.5).
 *
 * Enabled after sign-in like the navigation and features queries. Each
 * bundle is verified (shared ranges, SRI, signature) and imported in
 * dependency order through the shared registry; a failing bundle
 * records a visible, logged failure and never breaks the shell. Unknown
 * backends (404) and malformed payloads load nothing and stay silent —
 * the build-time modules are the default.
 */
export function useRuntimeModules(): RuntimeModuleStatus {
  const tenantId = useSessionStore((state) => state.tenantId);
  const reported = useRef(new Set<string>());
  const query = useQuery({
    queryKey: [...frontendModulesKeys.all, tenantId],
    enabled: tenantId !== null,
    staleTime: 60_000,
    queryFn: async ({ signal }): Promise<LoadedModules> => {
      const response = await getApi().getFrontendModules({ signal });
      const round = previousRound.then(() => loadRound(response, signal));
      previousRound = round.catch(() => undefined);
      return round;
    },
  });
  const navigating = useIsFetching({ queryKey: navigationKeys.all, predicate: isChanging });
  const gating = useIsFetching({ queryKey: featureKeys.all, predicate: isChanging });
  const listing = useIsFetching({ queryKey: frontendModulesKeys.all, predicate: isChanging });
  const failures = useMemo(() => query.data?.failures ?? [], [query.data]);
  useEffect(() => {
    for (const failure of failures) {
      const key = `${failure.module}@${failure.version}:${failure.reason}`;
      if (reported.current.has(key)) continue;
      reported.current.add(key);
      reportError(new Error(`runtime module ${failure.module} disabled: ${failure.reason}`), {
        boundary: `runtime-module:${failure.module}`,
      });
      const { module, reason, missing } = failure;
      toast.error(
        createElement(
          ModuleMessage,
          missing === undefined
            ? { id: "shell.module.load_failed_toast", values: { module, reason } }
            : { id: "shell.module.missing_hint", values: { module, missing: missing.join(", ") } },
        ),
      );
    }
  }, [failures]);
  const listError = query.error;
  useEffect(() => {
    if (listError === null) return;
    reportError(listError, { boundary: "runtime-module-list" });
    // `reportError` writes to the console in development only; this has to show on a live system.
    if (!import.meta.env.DEV) {
      console.error("[JustERP] The list of run-time modules could not be read.", listError);
    }
  }, [listError]);
  return {
    loaded: query.data?.loaded ?? [],
    failures,
    isLoading: query.isPending || listing + navigating + gating > 0,
    isError: query.isError && query.data === undefined,
    listError,
  };
}
