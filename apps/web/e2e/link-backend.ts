import { expect, type Page, type Route } from "@playwright/test";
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

export const META = {
  key: "test.Customer",
  module: "test",
  table: "test.customer",
  label: "Customer",
  title_field: "customer_name",
  search_fields: ["customer_name"],
  metadata_version: 1,
  fields: [
    { name: "customer_name", type: "data", label: "Customer name", required: true },
    {
      name: "primary_contact",
      type: "link",
      label: "Primary contact",
      options: { target: "test.Customer" },
    },
  ],
  views: {},
};

export const FORM_VIEW = {
  key: "test.Customer.form",
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main", columns: 1 },
      children: [
        { field: { id: "f_customer_name", field: "customer_name" } },
        { field: { id: "f_primary_contact", field: "primary_contact" } },
      ],
    },
  ],
};

export const LIST_VIEW = {
  key: "test.Customer.list",
  view_type: "list",
  layout: [
    {
      table: { id: "tbl_customers", default_sort_field: "modified_at" },
      children: [{ column: { id: "c_customer_name", field: "customer_name" } }],
    },
  ],
};

export const ACME = { id: "c1", name: "CUST-00001", customer_name: "Acme" };

/**
 * Hermetic backend for the link-widget specs: auth, navigation, metadata, a
 * tenant-scoped `search` endpoint (empty for unknown queries, proving hidden
 * records never reach the dropdown) and a `400` link error on save.
 */
export async function installBackend(page: Page): Promise<void> {
  // No Supabase stack in CI: stub the realtime channel (see icon-shell.spec.ts).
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
    let pathname = "";
    try {
      pathname = new URL(route.request().url()).pathname;
    } catch {
      return route.fulfill({ status: 400, body: "" });
    }
    if (pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [{ section: "Sales", label: "Customers", path: "/app/test.Customer" }],
      });
    }
    if (pathname.endsWith("/views/form")) return json(route, 200, FORM_VIEW);
    if (pathname.endsWith("/views/list")) return json(route, 200, LIST_VIEW);
    // Kanban/calendar views are not part of this backend: 404 so the
    // view hook falls back instead of parsing entity metadata as a view.
    if (pathname.includes("/views/")) return json(route, 404, { title: "not found" });
    return json(route, 200, META);
  });
  // Collection + search + document routes use pathname predicates: a plain
  // string pattern does not match when the client appends query params
  // (e.g. `?order_by=…&limit=20`), which the API then reports as a 401 and
  // the shell bounces back to `/login`. Specific routes register after the
  // collection so they win where both match.
  await page.route(
    (url) => url.pathname === "/api/v1/resource/test.Customer",
    async (route) => {
      if (route.request().method() === "POST") {
        return json(route, 400, {
          errors: [{ field: "primary_contact", message: "Primary contact does not exist." }],
        });
      }
      // One row so the spec can click through to the record client-side.
      return json(route, 200, {
        items: [
          {
            id: "rec-1",
            name: "CUST-00009",
            customer_name: "Globex",
            primary_contact: "c1",
            version: 2,
          },
        ],
        next_cursor: null,
      });
    },
  );
  await page.route(
    (url) => url.pathname === "/api/v1/resource/test.Customer/search",
    async (route) => {
      let raw = "";
      try {
        raw = new URL(route.request().url()).searchParams.get("q") ?? "";
      } catch {
        return route.fulfill({ status: 400, body: "" });
      }
      if (!raw.toLowerCase().includes("ac")) return json(route, 200, { items: [] });
      return json(route, 200, { items: [ACME] });
    },
  );
  await page.route(
    (url) => url.pathname === "/api/v1/resource/test.Customer/rec-1",
    async (route) => {
      if (route.request().method() === "GET") {
        return json(route, 200, {
          id: "rec-1",
          name: "CUST-00009",
          customer_name: "Globex",
          primary_contact: "c1",
          version: 2,
        });
      }
      return json(route, 200, {});
    },
  );
  // A stored link resolves its title through a plain get (id "c1" is Acme;
  // anything else is a record the caller cannot read).
  await page.route(
    (url) => url.pathname === "/api/v1/resource/test.Customer/c1",
    async (route) => json(route, 200, ACME),
  );
  // Record forms mount the Activity panel; the stubbed backend has no
  // timeline, so answer the documented empty shapes instead of falling
  // through to a real server.
  await stubEmptyActivity(page);
  // Cross-cutting shell endpoints the form probes on boot: without these
  // the requests fall through to a real server, 401 on the fake token
  // and bounce back to `/login` (issue #306).
  await stubFeatureVerdicts(page);
  await stubFrontendModulesEmpty(page);
  await stubTenantThemeAbsent(page);
  await stubThemeMode(page);
  await stubLanguagesEnglish(page);
  await stubStringsEmpty(page);
  // The form probes the share right for the More menu; this backend
  // grants none, so the Share entry stays hidden.
  await stubSharesDenied(page);
}

export async function signIn(page: Page): Promise<void> {
  await page.goto("/login?next=%2Fapp%2Ftest.Customer");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}
