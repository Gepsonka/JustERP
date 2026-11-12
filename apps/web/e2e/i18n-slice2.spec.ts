/**
 * Kernel language slice 2 end to end (issue #254): pseudo-locale coverage
 * per converted family (access, users/catalog, customization/home), one
 * pseudo-RTL layout check per family, and a German spot check for the
 * access matrix.
 *
 * Hermetic like every other spec: auth, profile, languages, strings,
 * navigation, theme mode and features are stubbed per language; the
 * catalogs under test are the real bundled JSON files. Family pages need
 * only their own data stubs (roles, modules, users); the shell stubs are
 * shared.
 */
import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import {
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubBrandingEmpty,
  stubTenantThemeDefault,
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

interface SliceBackend {
  language: string;
}

/** Minimal shell backend plus per-family data stubs. */
async function installBackend(page: Page, { language }: SliceBackend): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/profile", async (route) => {
    if (route.request().method() === "PATCH") {
      const body = (await route.request().postDataJSON()) as Record<string, unknown>;
      return json(route, 200, profile(language, body));
    }
    return json(route, 200, profile(language));
  });
  await page.route("**/api/v1/meta/languages", async (route) =>
    json(route, 200, {
      languages: [
        { code: "en", name: "English", english_name: "English", direction: "ltr" },
        { code: "de", name: "Deutsch", english_name: "German", direction: "ltr" },
        { code: "en-XA", name: "pseudo", english_name: "Pseudo", direction: "ltr", pseudo: true },
        {
          code: "ar-XB",
          name: "pseudo RTL",
          english_name: "Pseudo (right-to-left)",
          direction: "rtl",
          pseudo: true,
        },
      ],
      default_language: null,
      allowed_languages: ["en", "de", "en-XA", "ar-XB"],
      current: language,
    }),
  );
  await page.route("**/api/v1/meta/strings**", async (route) =>
    json(route, 200, { language, strings: {} }),
  );
  await page.route("**/api/v1/meta/theme/mode", async (route) =>
    json(route, 200, { mode: "light" }),
  );
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [
        { section: "Sales", label: "Customers", path: "/app/crm.Customer", icon: "Users" },
      ],
    }),
  );
  await stubFeatureVerdicts(page);
  await stubFrontendModulesEmpty(page);
  await stubBrandingEmpty(page);
  await stubTenantThemeDefault(page);
  // Home-page chart candidates resolve metadata per navigation entry
  // (issue #306): the aggregate endpoint feeds the chart cards, so answer
  // it empty like the record specs' backends do.
  await page.route("**/api/v1/meta/crm.Customer", async (route) =>
    json(route, 200, {
      key: "crm.Customer",
      module: "crm",
      table: "crm.customer",
      label: "Customers",
      title_field: "name",
      search_fields: ["name"],
      metadata_version: 1,
      fields: [{ name: "name", type: "data", label: "Name" }],
      views: {},
    }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/resource/crm.Customer/aggregate",
    async (route) => json(route, 200, { groups: [], total: 0 }),
  );
  // Family 1 (access): roles list for the roles page, matrix cells for
  // the German spot check.
  await page.route("**/api/v1/access/roles", async (route) =>
    json(route, 200, [
      {
        id: "role-admin",
        name: "Tenant Admin",
        description: null,
        desk_access: true,
        standard: true,
        member_count: 1,
        created_at: "2026-01-01T00:00:00Z",
      },
    ]),
  );
  await page.route("**/api/v1/access/matrix**", async (route) =>
    json(route, 200, {
      entity: "crm.Customer",
      rights: ["read", "write"],
      roles: [],
      cells: [],
    }),
  );
  await page.route("**/api/v1/access/users**", async (route) => json(route, 200, { items: [] }));
  // Family 2 (catalog): two modules so the cards render.
  await page.route("**/api/v1/modules**", async (route) =>
    json(route, 200, [
      {
        name: "crm",
        title: "CRM",
        application: true,
        category: "Sales",
        summary: "Customers",
        icon: "Users",
        installed: true,
        enabled: true,
        dependents: [],
        unmet_uses: [],
      },
    ]),
  );
  await page.route("**/api/v1/modules/*", async (route) =>
    json(route, 200, {
      name: "crm",
      title: "CRM",
      application: true,
      category: "Sales",
      summary: "Customers",
      icon: "Users",
      installed: true,
      enabled: true,
      dependents: [],
      unmet_uses: [],
      version: "1.0.0",
      author: null,
      website: null,
      depends: [],
      provides_entities: [],
      provides_roles: [],
      provides_features: [],
      unmet_uses_detail: [],
    }),
  );
  // Family 2 (users): one member so the table renders.
  await page.route("**/api/v1/users**", async (route) =>
    json(route, 200, {
      users: [
        {
          id: "user-1",
          email: "test@example.com",
          display_name: "Member",
          is_active: true,
          user_type: "system",
          roles: ["Tenant Admin"],
          role_ids: [],
          role_profiles: [],
          role_profile_ids: [],
          module_profiles: [],
          module_profile_ids: [],
          last_sign_in_at: null,
          member_since: null,
          deactivated_at: null,
        },
      ],
      total: 1,
    }),
  );
  await page.route("**/api/v1/users/assignables", async (route) =>
    json(route, 200, { roles: [], role_profiles: [] }),
  );
  await page.route("**/api/v1/invitations**", async (route) =>
    json(route, 200, { invitations: [], total: 0 }),
  );
}

function profile(language: string, patch: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "user-1",
    email: "test@example.com",
    display_name: "Member",
    user_type: "system",
    roles: ["Tenant Admin"],
    language,
    time_zone: "Europe/Vienna",
    default_company_id: null,
    last_sign_in_at: "2026-10-30T10:00:00Z",
    ...patch,
  };
}

/** Seed the cached (pre-auth) language, then open the sign-in page. */
async function gotoLogin(page: Page, language: string): Promise<void> {
  await page.addInitScript((cached) => {
    window.localStorage.setItem("justerp-language", cached);
  }, language);
  // Land on the stubbed profile page (issue #306): the default landing
  // has no hermetic backend here and would 401 the fake token.
  await page.goto("/login?next=%2Fapp%2Fprofile");
}

async function signIn(page: Page): Promise<void> {
  await page.locator('input[type="email"]').fill("test@example.com");
  await page.locator('input[type="password"]').fill("secret");
  await page.locator('form button[type="submit"]').click();
  await page.waitForURL(/\/app\//);
}

/** No horizontal overflow at the given viewport. */
async function expectNoOverflow(page: Page): Promise<void> {
  const overflow = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    inner: window.innerWidth,
  }));
  expect(overflow.scroll).toBeLessThanOrEqual(overflow.inner + 1);
}

test.describe("slice2 pseudo-locale per family", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("access roles page renders marked strings, no untranslated chrome", async ({ page }) => {
    await installBackend(page, { language: "en-XA" });
    await gotoLogin(page, "en-XA");
    await signIn(page);
    await page.goto("/app/admin/access/roles");
    await expect(page.getByRole("heading", { name: /⟦.*⟧/ }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: /⟦.*⟧/ }).first()).toBeVisible();
    await expectNoOverflow(page);
  });

  test("apps catalog renders marked strings, no untranslated chrome", async ({ page }) => {
    await installBackend(page, { language: "en-XA" });
    await gotoLogin(page, "en-XA");
    await signIn(page);
    await page.goto("/apps");
    await expect(page.getByRole("heading", { name: /⟦.*⟧/ }).first()).toBeVisible();
    await expectNoOverflow(page);
  });

  test("home page renders marked strings, no untranslated chrome", async ({ page }) => {
    await installBackend(page, { language: "en-XA" });
    await gotoLogin(page, "en-XA");
    await signIn(page);
    await page.goto("/");
    await expect(page.getByRole("heading", { name: /⟦.*⟧/ }).first()).toBeVisible();
    await expectNoOverflow(page);
  });
});

test.describe("slice2 pseudo-RTL layout per family", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("access roles page sets rtl and stays inside the viewport", async ({ page }) => {
    await installBackend(page, { language: "ar-XB" });
    await gotoLogin(page, "ar-XB");
    await signIn(page);
    await expect.poll(async () => page.evaluate(() => document.documentElement.dir)).toBe("rtl");
    await page.goto("/app/admin/access/roles");
    // Wait for the translated chrome (right-to-left pseudo strings carry U+202B) before measuring: a
    // heading that still shows a raw message key is far wider than any translation.
    await expect(page.getByRole("heading").first()).toHaveText(/\u202b/);
    await expectNoOverflow(page);
  });

  test("apps catalog sets rtl and stays inside the viewport", async ({ page }) => {
    await installBackend(page, { language: "ar-XB" });
    await gotoLogin(page, "ar-XB");
    await signIn(page);
    await expect.poll(async () => page.evaluate(() => document.documentElement.dir)).toBe("rtl");
    await page.goto("/apps");
    // Wait for the translated chrome (right-to-left pseudo strings carry U+202B) before measuring: a
    // heading that still shows a raw message key is far wider than any translation.
    await expect(page.getByRole("heading").first()).toHaveText(/\u202b/);
    await expectNoOverflow(page);
  });

  test("home page sets rtl and stays inside the viewport", async ({ page }) => {
    await installBackend(page, { language: "ar-XB" });
    await gotoLogin(page, "ar-XB");
    await signIn(page);
    await expect.poll(async () => page.evaluate(() => document.documentElement.dir)).toBe("rtl");
    await page.goto("/");
    // Wait for the translated chrome (right-to-left pseudo strings carry U+202B) before measuring: a
    // heading that still shows a raw message key is far wider than any translation.
    await expect(page.getByRole("heading").first()).toHaveText(/\u202b/);
    await expectNoOverflow(page);
  });
});

test.describe("german matrix spot check", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("permission matrix renders in German", async ({ page }) => {
    await installBackend(page, { language: "de" });
    await gotoLogin(page, "de");
    await signIn(page);
    await page.goto("/app/admin/access/matrix");
    await expect(page.getByText("Berechtigungsmatrix").first()).toBeVisible();
    await expect(page.getByText("Ebene 0")).toBeVisible();
  });
});
