import { expect, test, type Page, type Route } from "@playwright/test";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import {
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubLanguagesEnglish,
  stubSharesDenied,
  stubStringsEmpty,
  stubTenantThemeAbsent,
  stubThemeMode,
} from "./fixtures.js";

const ENTITY = "test.Customer";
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

interface FakeState {
  records: Record<string, unknown>[];
  sequence: number;
  /** Fail the next PATCH with 409 after applying a server-side change. */
  conflictOnce: boolean;
}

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

/** Fully mocked backend: Supabase Auth + compiled metadata + resource API. */
async function installBackend(page: Page, state: FakeState): Promise<void> {
  // No Supabase stack in CI: stub the realtime channel so the client
  // never attempts a real connection.
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => {
    const posted = route.request().postDataJSON() as { password?: string } | null;
    if (posted?.password === "secret") {
      return json(route, 200, SESSION);
    }
    return json(route, 400, {
      error: "invalid_credentials",
      msg: "Invalid login credentials",
      message: "Invalid login credentials",
    });
  });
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
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [{ section: "Entities", label: "Customer", path: "/app/test.Customer" }],
      });
    }
    const match = url.pathname.match(/\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/);
    const viewType = match?.[2] ?? null;
    if (viewType === null) {
      return json(route, 200, customerMeta, { ETag: '"1:abc"' });
    }
    // Kanban/calendar views are not part of this backend: 404 so the view
    // hook falls back instead of parsing the wrong view shape.
    if (viewType !== "form" && viewType !== "list") {
      return json(route, 404, { title: "not found" });
    }
    const view = viewType === "form" ? customerFormView : customerListView;
    if (view === undefined) return json(route, 404, { title: "not found" });
    return json(route, 200, view, { ETag: '"1:abc"' });
  });

  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/v1\/resource\/(.+?)(?:\/([^/]+))?$/);
    const id = match?.[2] ?? null;
    const method = route.request().method();

    if (method === "GET" && id === null) {
      const filters = url.searchParams.get("filters");
      const orderBy = url.searchParams.get("order_by");
      const limit = Number(url.searchParams.get("limit") ?? "20");
      const cursor = url.searchParams.get("cursor");
      let items = [...state.records];
      if (filters !== null && filters !== "") {
        const condition = JSON.parse(filters) as {
          field?: string;
          op?: string;
          value?: unknown;
        };
        items = items.filter((record) => {
          if (condition.field === undefined) return true;
          const actual = record[condition.field];
          if (condition.op === "=") return actual === condition.value;
          if (
            condition.op === "like" &&
            typeof actual === "string" &&
            typeof condition.value === "string"
          ) {
            return new RegExp(`^${condition.value.replace(/%/g, ".*")}$`, "i").test(actual);
          }
          return true;
        });
      }
      if (orderBy !== null && orderBy !== "") {
        const descending = orderBy.startsWith("-");
        const field = descending ? orderBy.slice(1) : orderBy;
        items.sort((a, b) => {
          const left = a[field];
          const right = b[field];
          if (left === right) return 0;
          if (left === undefined || left === null) return 1;
          if (right === undefined || right === null) return -1;
          return (left < right ? -1 : 1) * (descending ? -1 : 1);
        });
      }
      const offset = cursor === null ? 0 : Number(cursor);
      const page = items.slice(offset, offset + limit);
      const next = offset + limit < items.length ? String(offset + limit) : null;
      return json(route, 200, { items: page, next_cursor: next });
    }
    if (method === "GET" && id !== null) {
      const found = state.records.find((record) => record["id"] === id);
      if (found === undefined) return json(route, 404, { title: "not found" });
      return json(route, 200, found);
    }
    if (method === "POST") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const created = { ...body, id: `rec-${state.sequence}`, version: 1 };
      state.sequence += 1;
      state.records.push(created);
      return json(route, 201, created);
    }
    if ((method === "PATCH" || method === "PUT") && id !== null) {
      const index = state.records.findIndex((record) => record["id"] === id);
      if (index === -1) return json(route, 404, { title: "not found" });
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const current = state.records[index] as Record<string, unknown>;
      if (state.conflictOnce) {
        state.conflictOnce = false;
        state.records[index] = { ...current, phone: "server-wins", version: 2 };
        return json(route, 409, {
          title: "modified concurrently",
          details: { current_version: 2 },
        });
      }
      if (body["version"] !== current["version"]) {
        return json(route, 409, {
          title: "modified concurrently",
          details: { current_version: current["version"] },
        });
      }
      const next = { ...current, ...body, version: (current["version"] as number) + 1 };
      state.records[index] = next;
      return json(route, 200, next);
    }
    return route.fulfill({ status: 405, body: "" });
  });
  // The Activity panel mounts on every record form; feed it the
  // documented empty shapes (later registrations win over the catch-all).
  await stubEmptyActivity(page);
  // Cross-cutting shell endpoints probed on boot (issue #306).
  await stubFeatureVerdicts(page);
  await stubFrontendModulesEmpty(page);
  await stubTenantThemeAbsent(page);
  await stubThemeMode(page);
  await stubLanguagesEnglish(page);
  await stubStringsEmpty(page);
  // Record forms probe the share right for the More menu; none granted here.
  await stubSharesDenied(page);
}

function freshState(): FakeState {
  return {
    records: customerRecords.map((record) => ({ ...record })),
    sequence: customerRecords.length + 1,
    conflictOnce: false,
  };
}

async function signIn(page: Page, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  if (password === "secret") {
    // Wait for the sign-in to finish: a navigation right after the click would abort the
    // request, the session would never be stored and the app would bounce back to /login.
    await page.waitForURL(/\/app\//);
  }
}

test.describe("customer CRUD from metadata", () => {
  test("rejects bad credentials", async ({ page }) => {
    await installBackend(page, freshState());
    await signIn(page, "wrong");
    await expect(page.getByRole("alert")).toContainText("Invalid login credentials");
  });

  test("signs in and lists records", async ({ page }) => {
    await installBackend(page, freshState());
    await signIn(page, "secret");
    await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
    await expect(page.getByRole("table")).toContainText("Acme");
    await expect(page.getByRole("table")).toContainText("Globex");
  });

  test("creates a record from the generated form", async ({ page }) => {
    await installBackend(page, freshState());
    await signIn(page, "secret");
    await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();

    await page.getByRole("button", { name: "New", exact: true }).click();
    await page.getByLabel(/^email$/i).fill("hello@initech.example");
    await page.getByLabel(/customer name/i).fill("Initech");
    // The first fill after mount can race React's initial render; assert
    // every value immediately before submitting so a lost fill fails loudly.
    await expect(page.getByLabel(/customer name/i)).toHaveValue("Initech");
    await expect(page.getByLabel(/^email$/i)).toHaveValue("hello@initech.example");
    await page.getByRole("button", { name: "Save" }).click();

    await expect(page.getByText("Saved", { exact: true })).toBeVisible();
    await expect(page.getByLabel(/customer name/i)).toHaveValue("Initech");
  });

  test("edits a record and recovers from a conflict", async ({ page }) => {
    const state = freshState();
    state.conflictOnce = true;
    await installBackend(page, state);
    await signIn(page, "secret");
    await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();

    await page.getByRole("row", { name: /Acme/ }).click();
    await page.getByLabel(/^phone$/i).fill("555-0100");
    await expect(page.getByLabel(/^phone$/i)).toHaveValue("555-0100");
    await page.getByRole("button", { name: "Save" }).click();

    const banner = page.getByRole("alertdialog", { name: /changed by someone else/i });
    await expect(banner).toBeVisible();
    await banner.getByRole("button", { name: "Reload" }).click();
    await expect(page.getByLabel(/^phone$/i)).toHaveValue("server-wins");

    await page.getByLabel(/^phone$/i).fill("555-0100");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Saved", { exact: true })).toBeVisible();
  });
});
