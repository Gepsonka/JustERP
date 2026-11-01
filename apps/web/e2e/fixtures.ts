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
