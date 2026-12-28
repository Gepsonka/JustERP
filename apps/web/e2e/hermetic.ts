/**
 * Hermetic Playwright test object (issue #306): every spec runs against
 * fully stubbed backends, so any `/api` request no mock answers must fail
 * the test loudly instead of reaching a real service through the Vite
 * proxy (which 401s the fake e2e token, and the shell's global
 * `onUnauthorized` handler then bounces the app back to `/login`,
 * racing the test's next navigation).
 *
 * The guard registers first, so every stub a spec registers afterwards
 * wins for its own URLs (later registrations take precedence) and only
 * genuinely unmocked requests land here. Those are answered 500 (never
 * 401, so the session survives) and recorded; the teardown assertion
 * fails the test with the exact method + path to stub.
 *
 * Every spec imports `test` from here. `src/no-plain-playwright-test.test.ts`
 * keeps it that way, so a new spec cannot quietly fall back to the plain
 * Playwright object.
 */
import { expect, test as base, type Page } from "@playwright/test";
import { stubRecordRights } from "./fixtures.js";

async function guardUnmockedApi(page: Page, unmocked: string[]): Promise<void> {
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    unmocked.push(`${route.request().method()} ${url.pathname}${url.search}`);
    await route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ title: "unmocked hermetic API request" }),
    });
  });
}

/**
 * Every form asks printing whether there is a format to print with. By
 * default there is none, so no Print button; a spec about printing registers
 * its own answer afterwards and wins.
 */
async function noPrintFormats(page: Page): Promise<void> {
  await page.route("**/api/v1/m/printing/formats/choices?**", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
  );
}

/**
 * A company and a sales invoice draft ask what their documents still lack. By
 * default nothing; a spec about these hints registers its own answer afterwards
 * and wins.
 */
async function noDocumentHints(page: Page): Promise<void> {
  await page.route(/\/api\/v1\/(companies|invoicing\/sales-invoices)\/[^/]+\/hints$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ hints: [] }),
    }),
  );
}

/**
 * Reporting's card on the start page asks whether the user may read reports
 * and dashboards. By default they may not, so no card. A spec that ends on the
 * start page would otherwise fail whenever it stays long enough for the
 * question to be sent (issue #524).
 */
async function noReportingCard(page: Page): Promise<void> {
  await page.route(/\/api\/v1\/meta\/reporting\.(Report|Dashboard)$/, (route) =>
    route.fulfill({
      status: 403,
      contentType: "application/problem+json",
      body: JSON.stringify({ type: "forbidden", title: "Forbidden", status: 403 }),
    }),
  );
}

/**
 * Realtime is not part of the `/api` guard: specs that never exercise
 * subscriptions would otherwise open a live-hint stream against whatever
 * the shell was built with. Answer 200 with an idle SSE body (like
 * `fixtures.ts` does for other stubs) so subscribers stay quiet without
 * logging console errors; a spec that tests realtime registers its own
 * handler afterwards and wins.
 */
async function guardRealtime(page: Page): Promise<void> {
  await page.route("**/api/v1/realtime/stream**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: ": hermetic realtime stub\n\n",
    });
  });
}

/**
 * The auth sidecar is not part of the `/api` guard either: a spec that
 * never signs in still loads the session. Answer "signed out" by default;
 * specs that sign in register `stubAuth` (`auth-stubs.ts`) afterwards and win.
 */
async function guardAuth(page: Page): Promise<void> {
  await page.route("**/auth/**", async (route) => {
    const signedOut = new URL(route.request().url()).pathname.endsWith("/get-session");
    await route.fulfill({
      status: signedOut ? 200 : 401,
      contentType: "application/json",
      body: signedOut ? "null" : JSON.stringify({ message: "Unauthorized" }),
    });
  });
}

export const test = base.extend<{ unmockedApi: string[] }>({
  unmockedApi: [
    async ({ page }, use) => {
      const unmocked: string[] = [];
      await guardUnmockedApi(page, unmocked);
      await noPrintFormats(page);
      await stubRecordRights(page);
      await noDocumentHints(page);
      await noReportingCard(page);
      await guardRealtime(page);
      await guardAuth(page);
      await use(unmocked);
      expect(
        unmocked,
        `unmocked hermetic /api requests (stub them in the spec):\n${unmocked.join("\n")}`,
      ).toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };
