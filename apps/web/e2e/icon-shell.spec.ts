import type { Page, Route } from "@playwright/test";
import { customerListView, customerMeta } from "../src/test/fixtures.js";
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

/**
 * Hermetic backend whose navigation carries Lucide icon names, including
 * one unknown name to prove the neutral fallback renders in the shell.
 */
async function installBackend(page: Page): Promise<void> {
  // The hermetic backend has no Supabase stack: stub the realtime channel
  // so the client never attempts a real connection (a refused connection
  // logs a browser-level console error, which this spec asserts stays
  // absent). Closing immediately is enough — the shell needs no live data.
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    void ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [
          { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
          { section: "Sales", label: "Mystery", path: "/app/test.Mystery", icon: "NoSuchIcon" },
        ],
      });
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerListView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
}

async function expectShellIcons(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 800 });
  const errors: string[] = [];
  page.on("console", (message) => {
    // Fallback for the realtime stub above: ignore exactly a refused
    // realtime-channel connection (runner without a Supabase stack), and
    // keep failing on every other console error.
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      errors.push(message.text());
    }
  });
  await installBackend(page);
  await signIn(page);

  // Known icon name renders as an inline SVG…
  const customers = page.getByRole("link", { name: "Customers" });
  // …on desktop in the rail, on mobile inside the header sheet.
  if (width < 768) {
    await page.getByRole("button", { name: "Open header menu" }).click();
    const menu = page.getByRole("dialog", { name: "Header menu" });
    await expect(menu).toBeVisible();
    await expect(menu.getByRole("link", { name: "Customers" }).locator("svg")).toBeVisible();
    await expect(menu.getByRole("link", { name: "Mystery" }).locator("svg")).toBeVisible();
    await page.keyboard.press("Escape");
  } else {
    await expect(customers.locator("svg")).toBeVisible();
    // …and the unknown name falls back to the neutral icon, not nothing.
    await expect(page.getByRole("link", { name: "Mystery" }).locator("svg")).toBeVisible();
  }

  // The command palette carries the entry icons too.
  await page.keyboard.press("ControlOrMeta+k");
  const dialog = page.getByRole("dialog", { name: "Command palette" });
  await expect(dialog).toBeVisible();
  await expect(
    dialog.getByRole("option", { name: /Sales \/ Customers/ }).locator("svg"),
  ).toBeVisible();
  await page.keyboard.press("Escape");

  expect(errors).toEqual([]);
}

test("shell icons render from navigation icon names on desktop (light)", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await expectShellIcons(page, 1280);
});

test("shell icons render from navigation icon names on desktop (dark)", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await expectShellIcons(page, 1280);
});

test("shell icons render from navigation icon names at 375px (light)", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await expectShellIcons(page, 375);
});

test("shell icons render from navigation icon names at 375px (dark)", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await expectShellIcons(page, 375);
});
