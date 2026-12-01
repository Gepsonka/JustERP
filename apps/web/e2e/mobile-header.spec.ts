import type { Page, Route } from "@playwright/test";
import { customerListView, customerMeta, customerRecords } from "../src/test/fixtures.js";
import { expect, test } from "./hermetic.js";

const SUPABASE_USER = {
  id: "user-1",
  email: "test@example.com",
  aud: "authenticated",
  created_at: new Date().toISOString(),
};
const SESSION = {
  access_token: "e2e-token",
  token_type: "bearer",
  expires_in: 3600,
  refresh_token: "e2e-refresh",
  user: SUPABASE_USER,
};

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/** Minimal backend: sign-in plus the customer list the shell lands on. */
async function installBackend(page: Page): Promise<void> {
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  // The app shell shows the active tenant in the rail, so it lists
  // memberships on mount; without this the hermetic backend 401s and the
  // global unauthorized handler signs the test session straight back out.
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerListView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: customerRecords, next_cursor: null }),
  );
}

test.use({ viewport: { width: 375, height: 812 } });

test("header controls stay reachable at 375px", async ({ page }) => {
  await installBackend(page);
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();

  // The inline desktop controls collapse; the menu holds search, tenant
  // switch and sign-out instead.
  await page.getByRole("button", { name: "Open header menu" }).click();
  const menu = page.getByRole("dialog", { name: "Header menu" });
  await expect(menu).toBeVisible();
  await expect(menu.getByRole("button", { name: "Open command palette" })).toBeVisible();
  await expect(menu.getByRole("button", { name: "Switch tenant" })).toBeVisible();
  const signOut = menu.getByRole("button", { name: /sign out/i });
  await expect(signOut).toBeVisible();

  // The Radix Sheet slides in; wait until it has settled before measuring
  // (mid-animation frames sit off-viewport by design).
  await expect
    .poll(
      async () =>
        // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
        (await menu
          .getByRole("button")
          .first()
          .evaluate((button) => button.getBoundingClientRect().x)) ?? -1,
      { timeout: 5000 },
    )
    .toBeGreaterThanOrEqual(0);

  // Every menu control fits inside the 375px viewport (nothing clipped
  // right of the viewport, the original sign-out bug).
  const boxes = await menu.getByRole("button").evaluateAll((buttons) =>
    buttons.map((button) => {
      const rect = button.getBoundingClientRect();
      return { x: rect.x, width: rect.width };
    }),
  );
  expect(boxes.length).toBeGreaterThan(0);
  for (const box of boxes) {
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(375);
  }

  await signOut.click();
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
});
