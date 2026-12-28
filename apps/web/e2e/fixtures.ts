import type { DocumentRights } from "@justerp/engine";
import type { Page, Route } from "@playwright/test";

/**
 * Shared e2e fixtures: hermetic stubs for cross-cutting shell endpoints.
 *
 * Every spec mocks its own backend; this file holds the stubs every
 * backend needs so specs stay hermetic without duplicating them.
 * Register stubs after any `**`-catch-all route: later registrations
 * win, so a catch-all registered after the stub would shadow it.
 */

/** One feature verdict for `GET /api/v1/meta/features` (§9.12). */
export interface FeatureVerdictStub {
  id: string;
  available: boolean;
  provider?: string;
  reason?: string | null;
}

/** Kernel renderer flags on, as a configured deployment serves them. */
export const KERNEL_FEATURES_ON: FeatureVerdictStub[] = [
  { id: "views.kanban", available: true, provider: "core" },
  { id: "views.calendar", available: true, provider: "core" },
  { id: "comments", available: true, provider: "core" },
  { id: "themes", available: true, provider: "core" },
  { id: "attachments.upload", available: true, provider: "core" },
];

/**
 * Stub `GET /api/v1/meta/features` with the given verdicts (kernel
 * features on by default). Register after any `**\/api/v1/meta/**`
 * catch-all, which would otherwise answer with a metadata shape the
 * features parser rejects (and the shell would hide every gated
 * control, failing the spec for the wrong reason).
 */
export async function stubFeatureVerdicts(
  page: Page,
  verdicts: FeatureVerdictStub[] = KERNEL_FEATURES_ON,
): Promise<void> {
  await page.route("**/api/v1/meta/features", async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ features: verdicts }),
    });
  });
}

/**
 * Stub brand assets (`GET /api/v1/meta/branding`, issue #109) as
 * empty. Without this an unmocked request falls through to a real
 * server, 401s on the fake token and signs the session out mid-spec.
 * Answered 200 (not 404) so specs that assert zero console errors
 * stay quiet — a 404 fetch logs "Failed to load resource" in Chromium.
 */
export async function stubBrandingEmpty(page: Page): Promise<void> {
  await page.route("**/api/v1/meta/branding", async (route: Route) => {
    const url = new URL(route.request().url());
    if (url.pathname !== "/api/v1/meta/branding") return route.fallback();
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ logo: null, favicon: null }),
    });
  });
}

/**
 * Stub the document-share probe (`GET /api/v1/shares`, issue #92 slice 2)
 * as "no share right" (403). Form specs that never exercise sharing
 * need this so the probe does not fall through to a real server, where
 * the fake e2e token 401s and the shell bounces back to `/login`.
 * Specs that exercise sharing register their own handler afterwards.
 */
export async function stubSharesDenied(page: Page): Promise<void> {
  await page.route("**/api/v1/shares**", async (route: Route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        status: 403,
        contentType: "application/json",
        body: JSON.stringify({ title: "'share' not allowed" }),
      });
      return;
    }
    await route.fallback();
  });
}

/**
 * Stub the document-share probe (`GET /api/v1/shares`, issue #92 slice 2)
 * as granted with zero shares. Unlike `stubSharesDenied` this answers 200,
 * so specs that assert zero console errors stay quiet — a 403 fetch logs
 * "Failed to load resource" in Chromium even though the app handles it
 * by hiding the Share entry.
 */
export async function stubSharesGranted(page: Page): Promise<void> {
  await page.route("**/api/v1/shares**", async (route: Route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([]),
      });
      return;
    }
    await route.fallback();
  });
}

/**
 * Stub the tenant-theme fetch (`GET /api/v1/meta/theme`, issue #109) with
 * the built-in theme (empty CSS, no brand). Without this an unmocked
 * request falls through to a real server, 401s on the fake token and
 * signs the session out mid-spec. Answered 200 (not 404) so specs that
 * assert zero console errors stay quiet — a 404 fetch logs
 * "Failed to load resource" in Chromium.
 */
export async function stubTenantThemeDefault(page: Page): Promise<void> {
  await page.route("**/api/v1/meta/theme", async (route: Route) => {
    const url = new URL(route.request().url());
    // `/meta/theme/mode` has its own stub; only the bare theme endpoint
    // (with or without query params) answers here.
    if (url.pathname !== "/api/v1/meta/theme") return route.fallback();
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        id: "justerp",
        name: "JustERP",
        override: null,
        css: "",
        etag: '"default"',
      }),
    });
  });
}

/**
 * Stub the tenant theme-mode preference (`GET /api/v1/meta/theme/mode`).
 */
export async function stubThemeMode(page: Page, mode = "light"): Promise<void> {
  await page.route("**/api/v1/meta/theme/mode", async (route: Route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ mode }),
    });
  });
}

/**
 * Stub runtime frontend modules (`GET /api/v1/meta/frontend-modules`,
 * ARCHITECTURE.md §17.5) as none enabled. An unmocked request would
 * fall through and 401; a 404 resolves to an empty module list.
 */
export async function stubFrontendModulesEmpty(page: Page): Promise<void> {
  await page.route("**/api/v1/meta/frontend-modules", async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        modules: [],
        signing: { required: false, key_id: null, public_key: null },
      }),
    });
  });
}

/**
 * Stub the kernel language registry (`GET /api/v1/meta/languages`,
 * issue #254) with English resolved. Specs that test other languages
 * register their own handler afterwards (later registrations win).
 */
export async function stubLanguagesEnglish(page: Page): Promise<void> {
  await page.route("**/api/v1/meta/languages", async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        languages: [{ code: "en", name: "English", english_name: "English", direction: "ltr" }],
        default_language: null,
        allowed_languages: ["en"],
        current: "en",
      }),
    });
  });
}

/**
 * Stub tenant string overrides (`GET /api/v1/meta/strings`) as empty.
 */
export async function stubStringsEmpty(page: Page): Promise<void> {
  await page.route("**/api/v1/meta/strings**", async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ language: "en", strings: {} }),
    });
  });
}

/**
 * One call for every cross-cutting shell boot endpoint (issue #306).
 * Register AFTER any `**`-catch-all route so these specific stubs win.
 * Theme mode is deliberately excluded: specs that vary it (dark mode,
 * system) register their own `stubThemeMode` with the mode they need.
 */
export async function stubShellBoot(page: Page): Promise<void> {
  await stubFeatureVerdicts(page);
  await stubSharesDenied(page);
  await stubTenantThemeDefault(page);
  await stubBrandingEmpty(page);
  await stubFrontendModulesEmpty(page);
  await stubLanguagesEnglish(page);
  await stubStringsEmpty(page);
}

/**
 * The server's answer to what the user may do with a record; `recordRights`
 * says what it is without the right to write. Every spec has
 * one: a form without an answer stays closed. `stubEmptyActivity` registers it
 * again, for the specs that answer every address of their records.
 */
export async function stubRecordRights(
  page: Page,
  rights: DocumentRights = { write: true, read_only_fields: [] },
): Promise<void> {
  await page.route(/\/api\/v1\/resource\/[^/]+\/[^/]+\/rights$/, (route) =>
    route.fulfill({ json: rights }),
  );
}
