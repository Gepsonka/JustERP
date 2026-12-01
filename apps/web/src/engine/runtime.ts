import {
  frontendModulesKeys,
  frontendRegistry,
  loadRuntimeModules,
  useSessionStore,
  type RuntimeModuleFailure,
  type RuntimeModuleInfo,
} from "@justerp/engine";
import { toast } from "@justerp/ui";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";
import { getApi } from "../app/api.js";
import { reportError } from "../app/reportError.js";
import { wrapRuntimeModule } from "../app/RuntimeModuleBoundary.js";
import { frontendModules, frontendModuleVersions } from "../modules/index.js";
import { SHARED_VERSIONS } from "../shared/versions.js";

/** What the runtime loader settled on for this tenant and session. */
export interface RuntimeModuleStatus {
  /** Module names successfully registered this session. */
  loaded: string[];
  /** Per-module refusals (visible and logged, never fatal). */
  failures: RuntimeModuleFailure[];
  /** True while the tenant list or a bundle is still loading. */
  isLoading: boolean;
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
    queryFn: async ({ signal }): Promise<Omit<RuntimeModuleStatus, "isLoading">> => {
      const response = await getApi().getFrontendModules({ signal });
      if (response.modules.length === 0) return { loaded: [], failures: [] };
      const { loaded, failures } = await loadRuntimeModules(
        response.modules,
        bundledVersions(),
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
        for (const { href, integrity } of runtimeStylesheets(info)) {
          ensureRuntimeStylesheet(href, integrity);
        }
      }
      return { loaded: loaded.map((info) => info.module), failures };
    },
  });
  const failures = useMemo(() => query.data?.failures ?? [], [query.data]);
  useEffect(() => {
    for (const failure of failures) {
      const key = `${failure.module}@${failure.version}:${failure.reason}`;
      if (reported.current.has(key)) continue;
      reported.current.add(key);
      reportError(new Error(`runtime module ${failure.module} disabled: ${failure.reason}`), {
        boundary: `runtime-module:${failure.module}`,
      });
      toast.error(`Module ${failure.module} could not load: ${failure.reason}`);
    }
  }, [failures]);
  return {
    loaded: query.data?.loaded ?? [],
    failures,
    isLoading: query.isLoading,
  };
}
