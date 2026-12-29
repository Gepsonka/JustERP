import type { Page, Route } from "@playwright/test";
import { customerFormView, customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import { stubFrontendModulesEmpty } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

const RIGHTS = [
  "read",
  "write",
  "create",
  "delete",
  "submit",
  "cancel",
  "amend",
  "email",
  "export",
  "print",
  "share",
  "set_user_permissions",
];

function grants(overrides: Record<string, boolean> = {}): Record<string, boolean> {
  return Object.fromEntries(RIGHTS.map((right) => [right, overrides[right] ?? false]));
}

interface AccessState {
  roles: { id: string; name: string; standard: boolean; member_count: number }[];
  roleProfiles: {
    id: string;
    name: string;
    description: string | null;
    roles: string[];
    members: { id: string; label: string }[];
  }[];
  moduleProfiles: {
    id: string;
    name: string;
    description: string | null;
    blocked_modules: string[];
    members: { id: string; label: string }[];
  }[];
  userPermissions: {
    id: string;
    user_id: string;
    entity_key: string;
    value: string;
    apply_to_all: boolean;
    entities: string[];
    is_default: boolean;
  }[];
  matrixTenant: Record<string, boolean> | null;
  shares: { id: string; shared_with_user_id: string | null }[];
  sequence: number;
}

function freshAccessState(): AccessState {
  return {
    roles: [
      { id: "role-admin", name: "Tenant Admin", standard: true, member_count: 1 },
      { id: "role-staff", name: "Warehouse Staff", standard: false, member_count: 1 },
    ],
    roleProfiles: [],
    moduleProfiles: [],
    userPermissions: [],
    matrixTenant: null,
    shares: [],
    sequence: 1,
  };
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/** Stateful hermetic backend for the access admin flows (issue #92). */
async function installBackend(page: Page, state: AccessState): Promise<void> {
  // Auth + session (Tenant Admin, so the admin area renders).
  await stubAuth(page);
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  // Compiled metadata for the form-flow entity (shared fixtures, like
  // crud.spec.ts); everything else 404s. Registered BEFORE the specific
  // meta routes: Playwright matches the most recently registered route
  // first, so a catch-all registered last would swallow
  // `/meta/navigation` (see theme-editor.spec.ts).
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    const match = /\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/.exec(url.pathname);
    const viewType = match?.[2] ?? null;
    if (match?.[1] === "test.Customer" && viewType === null) {
      return json(route, 200, customerMeta);
    }
    // The record picker shows the titles of what it finds.
    if (match?.[1] === "crm.Customer" && viewType === null) {
      return json(route, 200, { ...customerMeta, key: "crm.Customer" });
    }
    if (match?.[1] === "test.Customer" && viewType !== null) {
      const view = viewType === "form" ? customerFormView : customerListView;
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
      if (view === undefined) return json(route, 404, { title: "not found" });
      return json(route, 200, view);
    }
    return json(route, 404, { title: "not found" });
  });
  await stubFrontendModulesEmpty(page);
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [
        { section: "Selling", label: "Customers", path: "/app/crm.Customer" },
        { section: "Test", label: "Test customer", path: "/app/test.Customer" },
      ],
    }),
  );
  await page.route("**/api/v1/meta/theme/mode", async (route) =>
    json(route, 200, { mode: "system" }),
  );
  // Apps catalog (module-profile block hint); an empty catalog also works.
  await page.route("**/api/v1/modules**", async (route) =>
    json(route, 200, [{ name: "accounting", title: "Accounting", enabled: true }]),
  );

  // Resource catch-all FIRST (specific access/activity routes register after).
  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname.endsWith("/search")) {
      return json(route, 200, {
        items: [{ id: "org-1", name: "CUST-1", customer_name: "Acme" }],
      });
    }
    const doc = /\/api\/v1\/resource\/(.+?)\/(.+)$/.exec(url.pathname);
    if (method === "GET" && doc) {
      return json(route, 200, {
        id: doc[2],
        version: 1,
        customer_name: "Acme",
        status: "Active",
      });
    }
    return json(route, 404, { title: "not found" });
  });

  // Access endpoints, in the shapes the UI consumes.
  await page.route("**/api/v1/access/users**", async (route) =>
    json(route, 200, {
      items: [{ id: "user-2", label: "Sam Seller", roles: ["Warehouse Staff"] }],
    }),
  );
  await page.route("**/api/v1/access/roles", async (route) => {
    const method = route.request().method();
    if (method === "GET") return json(route, 200, state.roles);
    const body = route.request().postDataJSON() as { name: string };
    const created = {
      id: `role-${state.sequence++}`,
      name: body.name,
      description: null,
      desk_access: true,
      standard: false,
      member_count: 0,
      created_at: "",
    };
    state.roles.push({ id: created.id, name: created.name, standard: false, member_count: 0 });
    return json(route, 201, created);
  });
  await page.route("**/api/v1/access/role-profiles", async (route) => {
    const method = route.request().method();
    if (method === "GET") {
      return json(
        route,
        200,
        state.roleProfiles.map((profile) => ({ ...profile, member_count: profile.members.length })),
      );
    }
    const body = route.request().postDataJSON() as {
      name: string;
      description?: string | null;
      roles?: string[];
    };
    const created = {
      id: `rp-${state.sequence++}`,
      name: body.name,
      description: body.description ?? null,
      roles: body.roles ?? [],
      members: [],
    };
    state.roleProfiles.push(created);
    return json(route, 201, { ...created, member_count: 0 });
  });
  await page.route("**/api/v1/access/role-profiles/*", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    const match = /\/api\/v1\/access\/role-profiles\/([^/]+)(?:\/members(?:\/(.+))?)?$/.exec(
      url.pathname,
    );
    const profile = state.roleProfiles.find((item) => item.id === match?.[1]);
    if (!profile) return json(route, 404, { title: "not found" });
    if (method === "GET") {
      return json(route, 200, { ...profile, member_count: profile.members.length });
    }
    if (method === "POST") {
      const body = route.request().postDataJSON() as { user_id: string };
      profile.members.push({ id: body.user_id, label: "Sam Seller" });
      return json(route, 201, { profile_id: profile.id });
    }
    return json(route, 404, { title: "not found" });
  });
  await page.route("**/api/v1/access/module-profiles", async (route) => {
    const method = route.request().method();
    if (method === "GET") {
      return json(
        route,
        200,
        state.moduleProfiles.map((profile) => ({
          ...profile,
          member_count: profile.members.length,
        })),
      );
    }
    const body = route.request().postDataJSON() as {
      name: string;
      description?: string | null;
      blocked_modules?: string[];
    };
    const created = {
      id: `mp-${state.sequence++}`,
      name: body.name,
      description: body.description ?? null,
      blocked_modules: body.blocked_modules ?? [],
      members: [],
    };
    state.moduleProfiles.push(created);
    return json(route, 201, { ...created, member_count: 0 });
  });
  await page.route("**/api/v1/access/user-permissions", async (route) => {
    const method = route.request().method();
    if (method === "GET") return json(route, 200, state.userPermissions);
    const body = route.request().postDataJSON() as {
      user_id?: string;
      user_ids?: string[];
      entity_key: string;
      value: string;
    };
    const ids = body.user_ids ?? (body.user_id ? [body.user_id] : []);
    for (const userId of ids) {
      state.userPermissions.push({
        id: `up-${state.sequence++}`,
        user_id: userId,
        entity_key: body.entity_key,
        value: body.value,
        apply_to_all: true,
        entities: [],
        is_default: false,
      });
    }
    if (body.user_ids) return json(route, 200, { created: ids.length, updated: 0 });
    return json(route, 201, state.userPermissions.at(-1));
  });
  await page.route("**/api/v1/access/user-permissions/*", async (route) => {
    await route.fulfill({ status: 204, body: "" });
  });
  await page.route("**/api/v1/access/matrix**", async (route) => {
    const method = route.request().method();
    if (method === "PUT") {
      const body = route.request().postDataJSON() as { rights: Record<string, boolean> };
      state.matrixTenant = body.rights;
      return json(route, 200, { reset: false, entity: "crm.Customer" });
    }
    if (method === "DELETE") {
      state.matrixTenant = null;
      return json(route, 200, { reset: true, entity: "crm.Customer" });
    }
    const module = grants({ read: true, write: true, create: true, delete: true });
    const effective =
      state.matrixTenant === null
        ? module
        : Object.fromEntries(
            RIGHTS.map((right) => [
              right,
              Boolean(state.matrixTenant?.[right]) && Boolean(module[right]),
            ]),
          );
    return json(route, 200, {
      entity: "crm.Customer",
      rights: RIGHTS,
      roles: state.roles,
      cells: [
        {
          role: "Tenant Admin",
          permlevel: 0,
          if_owner: false,
          module,
          tenant: state.matrixTenant,
          effective,
        },
      ],
    });
  });
  await page.route("**/api/v1/permissions/inspect**", async (route) =>
    json(route, 200, {
      user_id: "user-2",
      entity_key: "crm.Customer",
      right: "read",
      document_id: null,
      allowed: true,
      layers: [
        { layer: "module_profile", effect: "neutral", detail: {} },
        {
          layer: "role_rights",
          effect: "allow",
          detail: { granting_roles: ["Sales User"] },
        },
      ],
    }),
  );
  await page.route("**/api/v1/shares**", async (route) => {
    const method = route.request().method();
    if (method === "GET") return json(route, 200, state.shares);
    const body = route.request().postDataJSON() as { shared_with_user_id?: string | null };
    const created = {
      id: `share-${state.sequence++}`,
      shared_with_user_id: body.shared_with_user_id ?? null,
    };
    state.shares.push(created);
    return json(route, 201, created);
  });
  await stubEmptyActivity(page);
}

async function signIn(page: Page, next: string): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
}

test.describe("access management", () => {
  test("desktop: matrix change, save, reload keeps the override", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await installBackend(page, freshAccessState());
    await signIn(page, "/app/admin/access/matrix");
    await expect(page.getByRole("checkbox", { name: "Tenant Admin, level 0, read" })).toBeVisible();

    const deleteBox = page.getByRole("checkbox", { name: "Tenant Admin, level 0, delete" });
    await expect(deleteBox).toBeChecked();
    await deleteBox.click();
    await expect(page.getByText("Preview (1)")).toBeVisible();
    await page.getByRole("button", { name: "Save Tenant Admin level 0" }).click();
    await expect(page.getByText("Override", { exact: true })).toBeVisible();

    await page.reload();
    await expect(page.getByText("Override", { exact: true })).toBeVisible();
  });

  test("desktop dark: role profile, user permission, inspector", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.emulateMedia({ colorScheme: "dark" });
    await installBackend(page, freshAccessState());
    await signIn(page, "/app/admin/access/role-profiles");
    await expect(page.getByText("Role profiles", { exact: true }).first()).toBeVisible();

    await page.getByRole("button", { name: "Create role profile" }).click();
    await page.getByLabel("Name").fill("E2E Crew");
    await page.getByText("Warehouse Staff", { exact: true }).click();
    await page.getByRole("button", { name: "Create profile" }).click();
    await expect(page.getByRole("heading", { name: "E2E Crew" })).toBeVisible();
    await expect(page.getByText("0 members")).toBeVisible();

    await page.goto("/app/admin/access/user-permissions");
    await page.getByRole("button", { name: "Add User Permission" }).click();
    await page.getByLabel("Member", { exact: true }).selectOption("user-2");
    await page.getByLabel("Record", { exact: true }).fill("Acme");
    await page.getByRole("button", { name: "Pick record Acme (CUST-1)" }).click();
    await page.getByRole("button", { name: "Add restriction", exact: true }).click();
    await expect(page.getByRole("cell", { name: "Sam Seller" })).toBeVisible();

    await page.reload();
    await expect(page.getByRole("cell", { name: "Sam Seller" })).toBeVisible();

    await page.goto("/app/admin/access/inspector");
    await page.getByLabel("Member", { exact: true }).selectOption("user-2");
    await page.getByLabel("Entity").selectOption("crm.Customer");
    await page.getByRole("button", { name: "Inspect" }).click();
    await expect(page.getByText("Verdict: allowed")).toBeVisible();
    await expect(page.getByRole("region", { name: "Role rights" })).toContainText("allow");
  });

  test("the User Permission dialog fits a phone of 320 px", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 667 });
    await installBackend(page, freshAccessState());
    await page.route("**/api/v1/meta/navigation", (route) =>
      json(route, 200, {
        navigation: [
          { section: "Stock", label: "Stock", path: "/app/inventory.StockReconciliationSession" },
        ],
      }),
    );
    await signIn(page, "/app/admin/access/user-permissions");
    await page.getByRole("button", { name: "Add User Permission" }).click();
    const dialog = page.getByRole("dialog");
    for (const mode of ["single", "bulk"]) {
      if (mode === "bulk") await dialog.getByRole("group").getByRole("button").last().click();
      const tooWide = await dialog.evaluate((node) => {
        const inside = node.getBoundingClientRect().right - 24;
        return [...node.querySelectorAll("form *")].filter(
          (part) => part.getBoundingClientRect().right > inside + 1,
        ).length;
      });
      expect(tooWide, mode).toBe(0);
    }
  });

  test("mobile: matrix scrolls inside its container, share dialog works", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 667 });
    await installBackend(page, freshAccessState());
    await signIn(page, "/app/admin/access/matrix");
    await expect(page.getByRole("checkbox", { name: "Tenant Admin, level 0, read" })).toBeVisible();

    const pageOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(pageOverflow).toBeLessThanOrEqual(1);

    await page.goto("/app/test.Customer/rec-1");
    await expect(page.getByRole("heading", { name: "Acme" })).toBeVisible();
    await page.getByRole("button", { name: "More actions" }).click();
    await page.getByRole("menuitem", { name: "Share…" }).click();
    await page.getByLabel("Share with everyone in the company").click();
    await page.getByRole("button", { name: "Share", exact: true }).click();
    // Exact row text: the dialog label also contains "Everyone in the tenant".
    await expect(page.getByText("Everyone in the company — read", { exact: true })).toBeVisible();
  });

  test("mobile dark: roles and module profiles", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 667 });
    await page.emulateMedia({ colorScheme: "dark" });
    await installBackend(page, freshAccessState());
    await signIn(page, "/app/admin/access/roles");
    await expect(page.getByText("Roles", { exact: true }).first()).toBeVisible();

    await page.getByRole("button", { name: "Create role" }).click();
    await page.getByLabel("Name").fill("E2E Counter");
    await page.getByRole("button", { name: "Create role", exact: true }).click();
    await expect(page.getByRole("cell", { name: "E2E Counter", exact: true })).toBeVisible();

    await page.goto("/app/admin/access/module-profiles");
    await page.getByRole("button", { name: "Create module profile" }).click();
    await page.getByLabel("Name").fill("E2E Counter profile");
    await page.getByLabel(/Blocked modules/).fill("accounting");
    await page.getByRole("button", { name: "Create profile" }).click();
    await expect(page.getByRole("heading", { name: "E2E Counter profile" })).toBeVisible();
    await expect(page.getByText("accounting", { exact: true })).toBeVisible();
  });
});
