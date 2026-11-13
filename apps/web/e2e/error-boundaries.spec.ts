/**
 * Error-boundary end to end (issue 183): one failing panel or widget must
 * never unmount the page. Three forced failures — a malformed Activity
 * timeline response, a throwing field widget (`?throwWidget`, honoured in
 * dev builds only), and an aborted lazy chart chunk — each degrade to a
 * `role="alert"` fallback with Retry while the rest of the page keeps
 * working, at desktop and mobile widths.
 */
import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { customerFormView, customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubShellBoot, stubThemeMode } from "./fixtures.js";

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

const ENTITY = "crm.Customer";
const DOC = "11111111-1111-1111-1111-111111111111";
const CREATED_AT = "2026-10-31T11:58:00.000Z";

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function signIn(page: Page, next = "/app/crm.Customer", heading = "Customer"): Promise<void> {
  // Land on the first stubbed page each flow visits (issue #306): the
  // default landing has no hermetic backend here and would fall through
  // to a real server and 401 the fake token.
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: heading })).toBeVisible();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(`**${next}`);
}

/** Auth, metadata and document routes shared by the form-page scenarios. */
async function installFormBackend(page: Page): Promise<void> {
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
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [{ section: "Sales", label: "Customers", path: "/app/crm.Customer" }],
      });
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerFormView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    if (url.pathname.includes("/views/")) return json(route, 404, { title: "not found" });
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route(`**/api/v1/resource/${ENTITY}/${DOC}`, async (route) => {
    if (route.request().method() === "PATCH") {
      const payload = route.request().postDataJSON() as Record<string, unknown>;
      return json(route, 200, {
        id: DOC,
        customer_name: payload["customer_name"] ?? "Acme",
        email: null,
        phone: null,
        status: "Lead",
        notes: null,
        name: "CUST-00001",
        version: 2,
      });
    }
    return json(route, 200, {
      id: DOC,
      customer_name: "Acme",
      email: null,
      phone: null,
      status: "Lead",
      notes: null,
      name: "CUST-00001",
      version: 1,
    });
  });
  await stubEmptyActivity(page);
  await stubShellBoot(page);
  await stubThemeMode(page);
}

async function runMalformedTimeline(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 800 });
  await installFormBackend(page);
  // Registered after the empty stubs, so this wins: a comment row whose
  // `body` is an object, not a string. It passes the feed's shape filter
  // but throws when the row renders — the shape that took down the whole
  // form before boundaries existed (issues 168, 183).
  await page.route(`**/api/v1/resource/${ENTITY}/${DOC}/timeline*`, async (route) =>
    json(route, 200, {
      items: [
        {
          id: "evil-1",
          kind: "comment",
          action: "create",
          actor: { id: "user-1", label: "Ada Lovelace" },
          at: CREATED_AT,
          body: { unexpected: "shape" },
          mentions: [],
          edited: false,
        },
      ],
      next_cursor: null,
    }),
  );
  await page.route(`**/api/v1/resource/${ENTITY}/${DOC}/mentionable**`, async (route) =>
    json(route, 200, {
      items: [
        { id: "user-1", label: "Ada Lovelace" },
        { id: "user-2", label: "Alan Turing" },
      ],
    }),
  );
  await signIn(page);
  await page.goto(`/app/${ENTITY}/${DOC}`);
  await expect(page.getByRole("heading", { name: "Acme" })).toBeVisible();

  // The panel degrades; the form does not.
  const panel = page.getByTestId("activity-panel");
  await expect(
    panel.getByText("Something went wrong in this section.", { exact: true }),
  ).toBeVisible();
  await expect(panel.getByRole("button", { name: "Retry" })).toBeVisible();

  // The rest of the page keeps working: fields stay editable.
  const nameField = page.getByLabel(/Customer name/);
  await expect(nameField).toBeVisible();
  await nameField.fill("Acme Updated");
  await expect(page.getByRole("button", { name: "Save" })).toBeEnabled();
}

async function runThrowingWidget(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 800 });
  await installFormBackend(page);
  await signIn(page);
  // `throwWidget` is honoured in dev builds only; production ignores it.
  await page.goto(`/app/${ENTITY}/${DOC}?throwWidget=status`);
  await expect(page.getByRole("heading", { name: "Acme" })).toBeVisible();

  // The status widget degrades to an inline alert with Retry.
  await expect(page.getByText("Could not show this field.", { exact: true })).toBeVisible();

  // Every other field stays editable and the form stays saveable.
  const nameField = page.getByLabel(/Customer name/);
  await nameField.fill("Initech");
  await expect(page.getByText("Unsaved changes")).toBeVisible();

  const saved = page.waitForResponse(
    (response) => response.request().method() === "PATCH" && response.url().endsWith(`/${DOC}`),
  );
  await page.getByRole("button", { name: "Save" }).click();
  expect((await saved).ok()).toBe(true);

  // Sonner renders the confirmation from a deferred timer, which full-suite
  // load can postpone past the expectation window. The form adopting the
  // saved server state is the deterministic save signal (issue #308).
  await expect(page.getByText("Unsaved changes")).toBeHidden();
  await expect(nameField).toHaveValue("Initech");
}

interface HomeGroups {
  key: string;
  label: string;
  value: number;
}

async function runFailedChunk(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 800 });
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
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [
          { section: "Sales", label: "Customers", path: "/app/crm.Customer", icon: "Users" },
        ],
      });
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerListView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    if (url.pathname.includes("/views/")) return json(route, 404, { title: "not found" });
    return json(route, 200, customerMeta);
  });
  const groups: HomeGroups[] = [
    { key: "Active", label: "Active", value: 2 },
    { key: "Lead", label: "Lead", value: 1 },
  ];
  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/aggregate")) {
      return json(route, 200, {
        groups,
        total: groups.reduce((sum, group) => sum + group.value, 0),
      });
    }
    return json(route, 200, { items: [], next_cursor: null });
  });
  await stubEmptyActivity(page);
  await stubShellBoot(page);
  await stubThemeMode(page);

  await signIn(page, "/", "Home");
  // `?throwChunk` is honoured in dev builds only: the lazy chart import
  // rejects with a chunk-shaped error instead of loading.
  await page.goto("/?throwChunk=1");

  // The page shell and apps tiles keep working while the card fails.
  await expect(page.getByRole("heading", { name: "Home", exact: true })).toBeVisible();
  const apps = page.locator('section[aria-labelledby="home-apps-heading"]');
  await expect(apps.getByRole("link", { name: "Customers Sales" })).toBeVisible();
  await expect(
    page.getByText("Could not load this part of the app.", { exact: true }),
  ).toBeVisible();

  // Retry re-imports the chunk (the dev-only attempt counter proves the
  // loader ran again) instead of replaying a cached rejection.
  const attemptsBefore = await page.evaluate(
    () => (window as unknown as Record<string, unknown>)["__JUSTERP_CHUNK_ATTEMPTS__"] ?? 0,
  );
  expect(typeof attemptsBefore).toBe("number");
  expect(attemptsBefore as number).toBeGreaterThanOrEqual(1);
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(async () => {
    const attempts = (await page.evaluate(
      () => (window as unknown as Record<string, unknown>)["__JUSTERP_CHUNK_ATTEMPTS__"] ?? 0,
    )) as number;
    expect(attempts).toBeGreaterThan(attemptsBefore as number);
  }).toPass();

  // Without the flag the chunk loads: the live chart renders.
  await page.goto("/");
  await expect(page.getByRole("img", { name: "Customer by Status" })).toBeVisible();
  await expect(page.getByText("Active", { exact: true }).first()).toBeVisible();
}

test("malformed activity timeline keeps the form usable at 1280px", async ({ page }) => {
  await runMalformedTimeline(page, 1280);
});

test("malformed activity timeline keeps the form usable at 375px", async ({ page }) => {
  await runMalformedTimeline(page, 375);
});

test("throwing field widget keeps the form saveable at 1280px", async ({ page }) => {
  await runThrowingWidget(page, 1280);
});

test("throwing field widget keeps the form saveable at 375px", async ({ page }) => {
  await runThrowingWidget(page, 375);
});

test("failed chart chunk degrades with retry at 1280px", async ({ page }) => {
  await runFailedChunk(page, 1280);
});

test("failed chart chunk degrades with retry at 375px", async ({ page }) => {
  await runFailedChunk(page, 375);
});
