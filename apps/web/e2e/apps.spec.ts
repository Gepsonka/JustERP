import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { customerListView, customerMeta } from "../src/test/fixtures.js";

const SUPABASE_USER = {
  id: "user-1",
  email: "admin@example.com",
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

interface StubModule {
  name: string;
  title: string;
  application: boolean;
  category: string | null;
  summary: string;
  icon: string | null;
  installed: boolean;
  enabled: boolean;
  version: string;
  depends: string[];
  description: string;
  provides_entities: { key: string; label: string }[];
  provides_roles: string[];
  provides_features: string[];
  unmet_uses: { feature: string; fallback: string; providers: string[] }[];
}

const BASE_MODULES: StubModule[] = [
  {
    name: "crm",
    title: "CRM",
    application: true,
    category: "Sales",
    summary: "Track leads and opportunities",
    icon: "Users",
    installed: true,
    enabled: false,
    version: "1.4.0",
    depends: ["stock"],
    description: "Full pipeline management for sales teams.",
    provides_entities: [{ key: "crm.Lead", label: "Leads" }],
    provides_roles: ["Sales User"],
    provides_features: [],
    unmet_uses: [],
  },
  {
    name: "stock",
    title: "Inventory",
    application: true,
    category: "Inventory",
    summary: "Warehouses and stock moves",
    icon: "Boxes",
    installed: true,
    enabled: true,
    version: "2.1.0",
    depends: [],
    description: "Warehouses, stock moves and counts.",
    provides_entities: [],
    provides_roles: [],
    provides_features: [],
    unmet_uses: [],
  },
];

interface AppsBackend {
  /** `preview: true` on POST answers 403 (role revoked mid-session). */
  forbidPreview: boolean;
}

function summaryOf(module: StubModule): Record<string, unknown> {
  const { version, depends, description, ...summary } = module;
  void version;
  void depends;
  void description;
  return { ...summary, dependents: module.name === "stock" ? ["crm"] : [] };
}

/**
 * Hermetic backend for the Apps catalog: auth, tenant session, navigation
 * derived from the enabled modules (so the sidebar visibly updates after
 * enabling), and the module catalog endpoints with mutable state. Every
 * route the shell and the catalog pages request is mocked.
 */
async function installAppsBackend(page: Page, backend: AppsBackend): Promise<void> {
  const modules: StubModule[] = BASE_MODULES.map((module) => ({ ...module }));
  const posted: { url: string; body: unknown }[] = [];

  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  // Post-login landing (`DEFAULT_AFTER_LOGIN`) renders a record list:
  // generic metadata and empty rows, like the home harness.
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerListView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/meta/navigation", async (route) => {
    const navigation = [{ section: "Sales", label: "Customers", path: "/app/crm.Customer" }];
    for (const module of modules) {
      if (module.enabled) {
        navigation.push({
          section: module.category ?? "Apps",
          label: module.title,
          path: `/app/${module.name}.Root`,
        });
      }
    }
    return json(route, 200, { navigation });
  });
  await page.route("**/api/v1/modules**", async (route) => {
    const url = new URL(route.request().url());
    const match = /^\/api\/v1\/modules\/([^/]+)(\/(enable|disable))?$/.exec(url.pathname);
    if (route.request().method() === "GET" && url.pathname === "/api/v1/modules") {
      return json(route, 200, modules.map(summaryOf));
    }
    if (match !== null && route.request().method() === "GET") {
      const module = modules.find((item) => item.name === match[1]);
      if (module === undefined) return json(route, 404, { title: "Not found" });
      return json(route, 200, { ...summaryOf(module), ...module });
    }
    if (match !== null && route.request().method() === "POST") {
      const body = (await route.request().postDataJSON()) as {
        preview?: boolean;
        force?: boolean;
      } | null;
      posted.push({ url: url.pathname, body });
      if (backend.forbidPreview && body?.preview === true) {
        return json(route, 403, { title: "Only tenant admins may change module state." });
      }
      const module = modules.find((item) => item.name === match[1]);
      if (module === undefined) return json(route, 404, { title: "Not found" });
      if (match[3] === "enable") {
        if (body?.preview === true) {
          return json(route, 200, {
            requested: module.name,
            to_enable: [module.name, ...module.depends],
            already_enabled: [],
            applied: false,
          });
        }
        module.enabled = true;
        return json(route, 200, {
          requested: module.name,
          to_enable: [module.name, ...module.depends],
          already_enabled: [],
          applied: true,
        });
      }
      const dependents =
        module.name === "stock" ? modules.filter((item) => item.name === "crm") : [];
      if (body?.preview === true) {
        return json(route, 200, {
          target: module.name,
          to_disable: [module.name, ...dependents.map((item) => item.name)],
          unaffected: [],
          applied: false,
        });
      }
      if (dependents.length > 0 && body?.force !== true) {
        return json(route, 200, {
          target: module.name,
          to_disable: [module.name, ...dependents.map((item) => item.name)],
          unaffected: [],
          applied: false,
        });
      }
      module.enabled = false;
      for (const dependent of dependents) dependent.enabled = false;
      return json(route, 200, {
        target: module.name,
        to_disable: [module.name, ...dependents.map((item) => item.name)],
        unaffected: [],
        applied: true,
      });
    }
    return route.fallback();
  });
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("admin@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}

async function collectConsoleErrors(page: Page, ignore?: RegExp): Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      if (ignore !== undefined && ignore.test(message.text())) return;
      errors.push(message.text());
    }
  });
  return errors;
}

test("tenant admin enables an app end to end (desktop, light)", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = await collectConsoleErrors(page);
  await installAppsBackend(page, { forbidPreview: false });
  await signIn(page);

  // The sidebar offers the catalog to tenant admins.
  await page.getByRole("link", { name: "Apps catalog" }).click();
  await expect(page.getByRole("heading", { name: "Apps", exact: true })).toBeVisible();

  // Search narrows the grid to the CRM card (scoped to the page: the
  // rail also links enabled apps by name).
  const main = page.getByRole("main");
  await main.getByRole("searchbox", { name: "Search apps" }).fill("leads");
  await expect(main.getByRole("link", { name: /CRM — Disabled/ })).toBeVisible();
  await expect(main.getByRole("link", { name: /Inventory/ })).toHaveCount(0);

  // Detail page: description, version, dependencies, provides and the
  // Enable action. The breadcrumb shows the module title, not its key.
  await main.getByRole("link", { name: /CRM — Disabled/ }).click();
  await expect(page.getByRole("heading", { name: "CRM", exact: true })).toBeVisible();
  await expect(page.getByText("Full pipeline management for sales teams.")).toBeVisible();
  await expect(page.getByText("1.4.0")).toBeVisible();
  await expect(page.getByText("Leads", { exact: true })).toBeVisible();
  await expect(page.getByText("Sales User")).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toContainText("CRM");

  // Preview first: the dialog names the dependency, then applies.
  await page.getByRole("button", { name: "Enable", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Enable CRM?" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("stock", { exact: true })).toBeVisible();
  await dialog.getByRole("button", { name: "Enable", exact: true }).click();

  // The toast confirms; back on the catalog the badge flips, and the
  // sidebar gains the app.
  await expect(page.getByText("crm enabled (2 modules).")).toBeVisible();
  await main.getByRole("link", { name: "← Back to Apps" }).click();
  await expect(main.getByRole("link", { name: /CRM — Enabled/ })).toBeVisible();
  await expect(
    page.getByRole("navigation", { name: "Primary" }).getByRole("link", {
      name: "CRM",
    }),
  ).toBeVisible();
  expect(errors).toEqual([]);
});

test("disabling previews the cascade and needs acknowledgement (desktop, dark)", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = await collectConsoleErrors(page);
  await installAppsBackend(page, { forbidPreview: false });
  await signIn(page);

  await page.goto("/apps/stock");
  await expect(page.getByRole("heading", { name: "Inventory", exact: true })).toBeVisible();
  await expect(
    page.getByText("This module does not provide entities, roles or features."),
  ).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toContainText("Inventory");
  await page.getByRole("button", { name: "Disable", exact: true }).click();

  // The preview names the dependent first; confirmation stays disabled
  // until the cascade is explicitly acknowledged.
  const dialog = page.getByRole("dialog", { name: "Disable Inventory?" });
  await expect(dialog.getByText("crm", { exact: true })).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Disable", exact: true });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/I understand/).click();
  await confirm.click();

  await expect(page.getByText("stock disabled (2 modules).")).toBeVisible();
  expect(errors).toEqual([]);
});

test("catalog and detail render at 375px (light)", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  const errors = await collectConsoleErrors(page);
  await installAppsBackend(page, { forbidPreview: false });
  await signIn(page);

  await page.goto("/apps");
  await expect(page.getByRole("heading", { name: "Apps", exact: true })).toBeVisible();
  await page.getByRole("searchbox", { name: "Search apps" }).fill("inventory");
  await page.getByRole("link", { name: /Inventory — Enabled/ }).click();
  await expect(page.getByRole("heading", { name: "Inventory", exact: true })).toBeVisible();
  await expect(page.getByText("Warehouses, stock moves and counts.")).toBeVisible();
  await expect(
    page.getByText("This module does not provide entities, roles or features."),
  ).toBeVisible();
  expect(errors).toEqual([]);
});

test("a 403 preview explains the missing role", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  // The refused preview is the point of this test: the browser still
  // logs the 403 response, so it does not count as an app error.
  const errors = await collectConsoleErrors(page, /status of 403/);
  await installAppsBackend(page, { forbidPreview: true });
  await signIn(page);

  await page.goto("/apps/crm");
  await expect(page.getByRole("heading", { name: "CRM", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Enable", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Enable CRM?" });
  await expect(dialog.getByRole("alert")).toContainText("Only tenant admins");
  await expect(dialog.getByRole("button", { name: "Enable", exact: true })).toBeDisabled();
  expect(errors).toEqual([]);
});
