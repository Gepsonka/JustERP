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
 */
import { expect, test as base } from "@playwright/test";
import type { Page } from "@playwright/test";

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

export const test = base.extend<{ unmockedApi: string[] }>({
  unmockedApi: [
    async ({ page }, use) => {
      const unmocked: string[] = [];
      await guardUnmockedApi(page, unmocked);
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
