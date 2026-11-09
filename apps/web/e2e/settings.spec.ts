import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { settingsFormView, settingsMeta, settingsRecord } from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import {
  stubShellBoot,
  stubThemeMode,
} from "./fixtures.js";

const ENTITY = "test.Settings";
const SETTINGS_PATH = `/app/settings/${ENTITY}`;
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

function json(
  route: Route,
  status: number,
  body: unknown,
  headers?: Record<string, string>,
): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers,
    body: JSON.stringify(body),
  });
}

interface SettingsState {
  record: Record<string, unknown>;
}

/** Hermetic backend: Supabase Auth + settings document API + metadata. */
async function installBackend(page: Page, state: SettingsState): Promise<void> {
  // Realtime has no hermetic server: close the socket so subscription
  // retries never touch the network (issue #180 follows the crud specs).
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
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
    if (url.pathname.endsWith("/views/form")) return json(route, 200, settingsFormView);
    if (url.pathname.endsWith("/views/list")) {
      return json(route, 404, { title: "not found" });
    }
    return json(route, 200, settingsMeta, { ETag: '"1:abc"' });
  });
  // Registered after the meta catch-all: Playwright gives precedence to
  // the most recently registered matching route, so this wins over the
  // `**` above (same pattern as the activity specs).
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [
        { section: "Test", label: "Tickets", path: "/app/test.Ticket" },
        { section: "Test", label: "Settings", path: SETTINGS_PATH, singleton: true },
      ],
    }),
  );
  await page.route("**/api/v1/settings/**", async (route) => {
    const method = route.request().method();
    if (method === "GET") return json(route, 200, state.record);
    if (method === "PATCH") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const current = state.record;
      if (body["version"] !== current["version"]) {
        return json(route, 409, {
          title: "modified concurrently",
          details: { current_version: current["version"] },
        });
      }
      state.record = { ...current, ...body, version: (current["version"] as number) + 1 };
      return json(route, 200, state.record);
    }
    return route.fulfill({ status: 405, body: "" });
  });
  // The Activity panel mounts on the settings form too; feed it the
  // documented empty shapes (later registrations win over the catch-all).
  await stubEmptyActivity(page);
  // Cross-cutting shell endpoints probed on boot (issue #306). Settings
  // forms pass no document id to the record-actions menu, so they never
  // probe the share right (see the `settingsMode` branch in FormView) and
  // need no shares stub; the hermetic guard below fails the test if one
  // ever appears.
  await stubShellBoot(page);
  await stubThemeMode(page);
}

async function signIn(page: Page): Promise<void> {
  // Land on the stubbed settings form (issue #306): the default landing
  // has no hermetic backend here and would fall through to a real server.
  await page.goto("/login?next=%2Fapp%2Fsettings%2Ftest.Settings");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}

/** Open the Settings entry: desktop rail, or the Apps sheet on small screens. */
async function openSettings(page: Page, width: number): Promise<void> {
  if (width < 768) {
    await page.getByRole("button", { name: "Apps" }).click();
    const sheet = page.getByRole("dialog", { name: "Header menu" });
    await expect(sheet).toBeVisible();
    await sheet.getByRole("link", { name: "Settings", exact: true }).click();
  } else {
    const rail = page.getByRole("navigation", { name: "Primary" });
    await rail.getByRole("link", { name: "Settings", exact: true }).click();
  }
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
}

const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 375, height: 812 },
];
const SCHEMES = ["light", "dark"] as const;

test.describe("singleton settings page", () => {
  for (const viewport of VIEWPORTS) {
    for (const scheme of SCHEMES) {
      test(`edit, save and reload at ${viewport.width}px in ${scheme}`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await page.emulateMedia({ colorScheme: scheme });
        await installBackend(page, { record: { ...settingsRecord } });
        await signIn(page);

        // The singleton opens its form directly from the sidebar: no
        // list, no New, no delete around the settings values.
        await openSettings(page, viewport.width);
        await expect(page.getByLabel(/sender/i)).toHaveValue("ops@example.com");
        await expect(page.getByRole("button", { name: "New", exact: true })).toHaveCount(0);
        await expect(page.getByRole("button", { name: /delete/i })).toHaveCount(0);

        await page.getByLabel(/sender/i).fill("billing@example.com");
        await expect(page.getByLabel(/sender/i)).toHaveValue("billing@example.com");
        await page.getByRole("button", { name: "Save" }).click();
        await expect(page.getByText("Saved", { exact: true })).toBeVisible();

        // A reload reads the saved document back through the settings API.
        await page.reload();
        await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
        await expect(page.getByLabel(/sender/i)).toHaveValue("billing@example.com");
      });
    }
  }
});
