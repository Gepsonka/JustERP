import {
  ApiError,
  frontendRegistry,
  groupNavigation,
  isSettingsEntry,
  navigationKeys,
  useI18nOptional,
  useSessionStore,
  type FrontendNavigationEntry,
  type NavigationSection,
} from "@justerp/engine";
import { useQuery } from "@tanstack/react-query";
import { getApi } from "../app/api.js";
import { kernelFrontendModule } from "../kernelFrontend.js";
import { TEMP_ENTITY_LIST } from "./entities.js";

/** Where the sidebar entries came from (shown in the empty state). */
export type NavigationSource = "api" | "registry";

/** Sidebar navigation: grouped sections plus the source behind them. */
export interface Navigation {
  sections: NavigationSection[];
  /** Singleton settings entries grouped by app (issue #180). */
  settingsSections: NavigationSection[];
  entries: FrontendNavigationEntry[];
  source: NavigationSource;
}

/**
 * Last-resort sidebar entries while neither the endpoint nor any module
 * ships navigation: the legacy entity list as `/app/{entity}` links.
 * Exported for tests.
 */
export function legacyEntityEntries(): FrontendNavigationEntry[] {
  return TEMP_ENTITY_LIST.map((entity) => {
    const [, name] = entity.split(".");
    return { section: "Entities", label: name ?? entity, path: `/app/${entity}` };
  });
}

/** Split raw entries into app sections vs the Settings area (#180). Exported for tests. */
export function splitNavigation(
  entries: FrontendNavigationEntry[],
): Pick<Navigation, "sections" | "settingsSections"> {
  return {
    sections: groupNavigation(entries.filter((entry) => !isSettingsEntry(entry))),
    settingsSections: groupNavigation(entries.filter((entry) => isSettingsEntry(entry))),
  };
}
/**
 * Shell navigation from `GET /api/v1/meta/navigation`, already filtered to
 * the tenant's enabled modules (`ARCHITECTURE.md` §12, §17.5). Gated on
 * sign-in like the metadata hooks.
 *
 * Fallback: the endpoint lands with ticket #24, concurrently with this
 * shell. While it 404s, navigation comes from the local frontend registry
 * (build-time modules, `ARCHITECTURE.md` §17.5 Phase 1). Any other error —
 * notably 403 with the server's `forbidden` title — surfaces to the shell
 * instead of silently rendering an empty sidebar.
 */
export function useNavigation() {
  const tenantId = useSessionStore((state) => state.tenantId);
  const language = useI18nOptional()?.language ?? "en";
  const query = useQuery({
    queryKey: navigationKeys.forLanguage(language),
    enabled: tenantId !== null,
    staleTime: 30_000,
    queryFn: async ({ signal }): Promise<Navigation> => {
      try {
        const response = await getApi().getNavigation({ signal });
        if (response.enabled_modules !== undefined) {
          // The list names modules only; the kernel's own widgets stay on.
          frontendRegistry.setEnabledModules([
            kernelFrontendModule.name,
            ...response.enabled_modules,
          ]);
        }
        return {
          ...splitNavigation(response.navigation),
          entries: response.navigation,
          source: "api",
        };
      } catch (caught) {
        // Backend predates the endpoint: render build-time modules, and
        // while no module ships navigation yet, the legacy entity list.
        if (caught instanceof ApiError && caught.isNotFound()) {
          const fromRegistry = frontendRegistry.getNavigation();
          const entries: FrontendNavigationEntry[] =
            fromRegistry.length > 0 ? fromRegistry : legacyEntityEntries();
          return { ...splitNavigation(entries), entries, source: "registry" };
        }
        throw caught;
      }
    },
  });

  return query;
}
