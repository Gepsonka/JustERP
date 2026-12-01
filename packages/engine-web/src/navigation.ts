import { z } from "zod";
import type { FrontendNavigationEntry } from "./define-module.js";

/**
 * Navigation payload for `GET /api/v1/meta/navigation`
 * (`ARCHITECTURE.md` §12, §17.5): the menus of the tenant's enabled
 * modules, already filtered by the backend. The entry shape mirrors
 * {@link FrontendNavigationEntry} so the shell renders API and registry
 * navigation identically.
 *
 * `enabled_modules` lets the shell filter the local frontend registry
 * (widgets, slots, routes, actions) to the same set without a second
 * round trip. It is optional so older backends that only send `navigation`
 * keep working.
 */
export const navigationEntrySchema = z.object({
  section: z.string().min(1),
  label: z.string().min(1),
  path: z.string().startsWith("/"),
  icon: z
    .string()
    .optional()
    .describe(
      'Lucide icon name (PascalCase like "Gift", or kebab-case like "shopping-cart") rendered by the shared Icon component; unknown names fall back to a neutral icon.',
    ),
  // Singleton settings entities (issue #180): the backend sets `true` and
  // links straight to `/app/settings/{entity}`. Absent for every other
  // row so older payloads keep validating.
  singleton: z.boolean().optional(),
});

export const navigationResponseSchema = z.object({
  navigation: z.array(navigationEntrySchema),
  enabled_modules: z.array(z.string().min(1)).optional(),
});

export interface NavigationResponse {
  navigation: FrontendNavigationEntry[];
  enabled_modules?: string[];
}

/**
 * Validate an unknown payload as a navigation response. Returns the typed
 * entries (plus `enabled_modules` when present) or throws a descriptive
 * error naming the first problem. The shell falls back to registry
 * navigation when the endpoint itself 404s, but a 200 with an invalid
 * shape is a backend bug and must surface, never silently render empty.
 */
export function parseNavigationResponse(payload: unknown): NavigationResponse {
  const parsed = navigationResponseSchema.safeParse(payload);
  if (!parsed.success) {
    const first = parsed.error.issues[0];
    throw new Error(
      `Invalid navigation response${first !== undefined ? `: ${first.path.join(".")} — ${first.message}` : ""}`,
    );
  }
  const response: NavigationResponse = { navigation: parsed.data.navigation };
  if (parsed.data.enabled_modules !== undefined) {
    response.enabled_modules = parsed.data.enabled_modules;
  }
  return response;
}

/** One sidebar section with its entries, in first-seen order. */
export interface NavigationSection {
  name: string;
  items: FrontendNavigationEntry[];
}

/** Prefix every singleton settings form lives under (issue #180). */
export const SETTINGS_PATH_PREFIX = "/app/settings/";

/** Form path for one entity's settings page, e.g. `/app/settings/test.Settings`. */
export function settingsPathFor(entity: string): string {
  return `${SETTINGS_PATH_PREFIX}${entity}`;
}

/** Entity key from a settings path, or `null` for any other path. */
export function entityFromSettingsPath(path: string): string | null {
  if (!path.startsWith(SETTINGS_PATH_PREFIX)) return null;
  const entity = path.slice(SETTINGS_PATH_PREFIX.length);
  return entity.length > 0 && !entity.includes("/") ? entity : null;
}

/**
 * True when the entry is a singleton settings row (issue #180): flagged
 * by the backend, or already pointing at a settings path (registry
 * entries from older backends). The shell renders these in its Settings
 * area instead of under the app's regular navigation.
 */
export function isSettingsEntry(entry: FrontendNavigationEntry): boolean {
  return entry.singleton === true || entityFromSettingsPath(entry.path) !== null;
}

/**
 * Group flat navigation entries by `section`, preserving first-seen order
 * of both sections and entries. Pure: the sidebar renders sections.
 */
export function groupNavigation(entries: readonly FrontendNavigationEntry[]): NavigationSection[] {
  const sections: NavigationSection[] = [];
  const byName = new Map<string, NavigationSection>();
  for (const entry of entries) {
    let section = byName.get(entry.section);
    if (section === undefined) {
      section = { name: entry.section, items: [] };
      byName.set(entry.section, section);
      sections.push(section);
    }
    section.items.push(entry);
  }
  return sections;
}
