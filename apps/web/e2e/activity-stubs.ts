import type { Page, Route } from "@playwright/test";
import { stubRecordRights } from "./fixtures.js";

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/**
 * Answer the Activity panel routes with empty payloads (issue 168
 * follow-up). Specs whose resource catch-all would otherwise answer the
 * timeline/mentionable/comments paths with document lists — rows without
 * `kind`/`actor`/`at` — must call this AFTER registering that catch-all
 * (later registrations win), so the panel feeds on the documented empty
 * shapes instead of garbage. The rights of a record are asked for below the
 * same address, so they are answered here too.
 */
export async function stubEmptyActivity(page: Page): Promise<void> {
  await stubRecordRights(page);
  await page.route(
    (url) => url.pathname.endsWith("/timeline"),
    async (route) => json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route(
    (url) => url.pathname.endsWith("/mentionable"),
    async (route) => json(route, 200, { items: [] }),
  );
  await page.route(
    (url) => url.pathname.endsWith("/comments"),
    async (route) => {
      if (route.request().method() === "GET") {
        return json(route, 200, { items: [], next_cursor: null });
      }
      return route.fallback();
    },
  );
}
