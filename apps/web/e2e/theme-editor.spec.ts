import type { Page, Route } from "@playwright/test";
import { stubEmptyActivity } from "./activity-stubs.js";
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

interface ThemeState {
  override: Record<string, unknown> | null;
  etag: string;
}

/**
 * Stateful hermetic backend for the theme editor flow (issue #109). Auth,
 * navigation, and the tenant theme endpoints are mocked (the real API shape
 * is covered by pytest); the theme endpoints move together the way the real
 * API does: saving changes the ETag and the compiled CSS carries the saved
 * primary color, so a reload visibly keeps the tenant theme.
 */
async function installBackend(page: Page, state: ThemeState): Promise<void> {
  // No Supabase stack in CI: stub the realtime channel (see icon-shell.spec.ts).
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    void ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  // Tenant Admin: the theme editor route is admin-guarded.
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, { navigation: [] }),
  );
  // Company list for the editor scope picker (empty here; the company
  // test below registers its own). Without this the query escapes to
  // the dev server and a 401 bounces the shell back to /login.
  await page.route("**/api/v1/resource/core.Company**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route("**/api/v1/meta/**", async (route) =>
    json(route, 404, { errors: [{ field: "", message: "Not found" }] }),
  );
  // Playwright matches the most recently registered route first, so the
  // specific theme routes register AFTER the meta catch-all above.
  await page.route("**/api/v1/meta/theme/mode", async (route) =>
    json(route, 200, { mode: "system" }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/meta/theme",
    async (route) => {
      const method = route.request().method();
      if (method === "PUT") {
        state.override = route.request().postDataJSON() as Record<string, unknown>;
        state.etag = '"e2e-saved"';
        const colors = state.override.colors as Record<string, unknown> | undefined;
        const primary = colors?.primary as { light?: string; dark?: string } | undefined;
        const saved = typeof primary?.light === "string" ? primary.light : "#8a2be2";
        return json(route, 200, {
          id: "custom",
          name: "Custom theme",
          override: state.override,
          css: `:root{--e2e-saved:1;--e2e-primary:${saved};}`,
          etag: state.etag,
        });
      }
      if (method === "DELETE") {
        state.override = null;
        state.etag = '"e2e-default"';
        return route.fulfill({ status: 204, body: "" });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        headers: { ETag: state.etag },
        body: JSON.stringify({
          id: state.override === null ? "justerp" : "custom",
          name: state.override === null ? "JustERP" : "Custom theme",
          override: state.override,
          css:
            state.override === null
              ? ":root{--e2e-default:1;}"
              : ":root{--e2e-saved:1;--e2e-primary:#8a2be2;}",
          etag: state.etag,
        }),
      });
    },
  );
  await stubEmptyActivity(page);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login?next=%2Fapp%2Fadmin%2Ftheme");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("region", { name: "light mode preview" })).toBeVisible();
}

/** Read a style element's CSS (toContainText skips non-rendered nodes). */
async function styleCss(page: Page, id: string): Promise<string> {
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
  return page.locator(`#${id}`).evaluate((el) => el.textContent ?? "");
}

/** Drive every failing pair to its suggestion until none is left. */
async function applyAllSuggestions(page: Page): Promise<void> {
  for (let i = 0; i < 10; i++) {
    const buttons = page.getByRole("button", { name: /Use #/ });
    if ((await buttons.count()) === 0) break;
    const first = buttons.first();
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    if (first === undefined) break;
    await first.click();
  }
  await expect(page.getByRole("button", { name: /Use #/ })).toHaveCount(0);
}

test.describe("tenant theme editor", () => {
  test("brand logo loads with the bearer token into a blob URL", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await installBackend(page, { override: null, etag: '"e2e-default"' });
    const seenAuth: (string | null)[] = [];
    await page.route("**/api/v1/meta/branding", async (route) =>
      json(route, 200, {
        logo: {
          media_type: "image/png",
          byte_size: 8,
          updated_at: "2026-01-01T00:00:00Z",
          url: "/api/v1/meta/branding/logo/content",
        },
        favicon: null,
      }),
    );
    // A 1x1 PNG: magic bytes the server sniffs before serving.
    const png = Buffer.from([
      0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44,
      0x52, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01, 0x08, 0x02, 0x00, 0x00, 0x00, 0x90,
      0x77, 0x53, 0xde,
    ]);
    await page.route("**/api/v1/meta/branding/logo/content", async (route) => {
      seenAuth.push(route.request().headers().authorization ?? null);
      await route.fulfill({
        status: 200,
        contentType: "image/png",
        body: png,
      });
    });
    await signIn(page);

    // The content request carries the bearer token (no Authorization
    // header is possible on a bare <img>), and the preview renders a
    // blob URL — never the bearer-only /api/ path.
    await expect
      .poll(() => page.locator('section[aria-labelledby="theme-assets"] img').count(), {
        timeout: 10000,
      })
      .toBe(1);
    expect(seenAuth.length).toBeGreaterThanOrEqual(1);
    expect(new Set(seenAuth)).toEqual(new Set(["Bearer e2e-token"]));
    const src = await page
      .locator('section[aria-labelledby="theme-assets"] img')
      .getAttribute("src");
    expect(src).toMatch(/^blob:/);
    expect(await page.locator('img[src^="/api/"]').count()).toBe(0);
    expect(await page.locator('link[rel="icon"][href^="/api/"]').count()).toBe(0);
  });
  test("desktop: recolor and radius preview in both modes, contrast blocks save, reload keeps it", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await installBackend(page, { override: null, etag: '"e2e-default"' });
    await signIn(page);

    // Both mode previews render the live draft.
    await expect(page.getByRole("region", { name: "light mode preview" })).toBeVisible();
    await expect(page.getByRole("region", { name: "dark mode preview" })).toBeVisible();

    // Recolor the brand primary and widen the corner radius.
    await page.getByLabel("primary light value (hex or {alias})").fill("#8a2be2");
    await page.getByRole("button", { name: "Round", exact: true }).click();
    await expect
      .poll(() => styleCss(page, "justerp-theme-preview"), { timeout: 10000 })
      .toContain("#8a2be2");
    await expect
      .poll(() => styleCss(page, "justerp-theme-preview"), { timeout: 10000 })
      .toContain("12px");

    // A pale primary breaks the aliased ring/chart pairs: every failure is
    // listed and Save stays disabled until each pair is repaired.
    await page.getByLabel("primary light value (hex or {alias})").fill("#eeeeee");
    await expect(page.getByRole("button", { name: "Save theme" })).toBeDisabled();
    await expect(page.getByText(/needs 3:1/).first()).toBeVisible();
    await applyAllSuggestions(page);
    await expect(page.getByRole("button", { name: "Save theme" })).toBeEnabled();

    // Restore a valid primary, save, and prove the tenant theme applies.
    await page.getByLabel("primary light value (hex or {alias})").fill("#8a2be2");
    await page.getByRole("button", { name: "Save theme" }).click();
    await expect
      .poll(() => styleCss(page, "justerp-tenant-theme"), { timeout: 10000 })
      .toContain("--e2e-saved:1");
    await expect(page.locator("html")).toHaveAttribute("data-brand", "custom");

    // Reload: the cached tenant theme paints without a round trip.
    await page.reload();
    await expect
      .poll(() => styleCss(page, "justerp-tenant-theme"), { timeout: 10000 })
      .toContain("--e2e-saved:1");
    await expect(page.locator("html")).toHaveAttribute("data-brand", "custom");
  });

  test("mobile: recolor, save, and reload keep the theme at 375px", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 667 });
    await installBackend(page, { override: null, etag: '"e2e-default"' });
    await signIn(page);

    await expect(page.getByRole("region", { name: "light mode preview" })).toBeVisible();
    await page.getByLabel("primary light value (hex or {alias})").fill("#8a2be2");
    await expect
      .poll(() => styleCss(page, "justerp-theme-preview"), { timeout: 10000 })
      .toContain("#8a2be2");

    await page.getByRole("button", { name: "Save theme" }).click();
    await expect
      .poll(() => styleCss(page, "justerp-tenant-theme"), { timeout: 10000 })
      .toContain("--e2e-saved:1");

    await page.reload();
    await expect
      .poll(() => styleCss(page, "justerp-tenant-theme"), { timeout: 10000 })
      .toContain("--e2e-saved:1");
    await expect(page.locator("html")).toHaveAttribute("data-brand", "custom");
  });

  test("company: the default company's layer applies at boot and survives reload", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const state: ThemeState = { override: null, etag: '"e2e-default"' };
    await installBackend(page, state);
    // The caller's default company (on the tenants membership) selects the
    // company layer; the company theme endpoint serves the merged CSS the
    // way the real API does.
    await page.route("**/api/v1/session/tenants", async (route) =>
      json(route, 200, [
        {
          id: "tenant-1",
          name: "Acme",
          slug: "acme",
          current: true,
          default_company_id: "company-1",
        },
      ]),
    );
    await page.route("**/api/v1/resource/core.Company**", async (route) =>
      json(route, 200, {
        items: [{ id: "company-1", name: "berlin", company_name: "Berlin" }],
        next_cursor: null,
      }),
    );
    interface CompanyTheme {
      id: string;
      name: string;
      override: { extends: string; colors: { sidebar: string } };
      company_layer: Record<string, unknown>;
      company_id: string;
      css: string;
      etag: string;
    }
    const companyTheme: CompanyTheme = {
      id: "berlin",
      name: "Berlin",
      override: { extends: "justerp", colors: { sidebar: "#101010" } },
      company_layer: { extends: "justerp", colors: { sidebar: "#101010" } },
      company_id: "company-1",
      css: ":root{--e2e-company:1;}",
      etag: '"e2e-company"',
    };
    await page.route(
      (url) => url.pathname === "/api/v1/meta/theme/companies/company-1",
      async (route) => {
        if (route.request().method() === "PUT") {
          const layer = route.request().postDataJSON() as Record<string, unknown>;
          companyTheme.company_layer = layer;
          companyTheme.override = { extends: "justerp", colors: { sidebar: "#202020" } };
          companyTheme.css = ":root{--e2e-company-saved:1;}";
          companyTheme.etag = '"e2e-company-saved"';
          return json(route, 200, { ...companyTheme });
        }
        return json(route, 200, { ...companyTheme });
      },
    );
    await signIn(page);

    // The company layer paints and scopes data-brand to the company brand.
    await expect
      .poll(() => styleCss(page, "justerp-tenant-theme"), { timeout: 10000 })
      .toContain("--e2e-company:1");
    await expect(page.locator("html")).toHaveAttribute("data-brand", "berlin");

    // The editor offers the company scope once the company list loads.
    await expect(page.getByRole("combobox", { name: "Scope" })).toBeVisible();
    await page.getByRole("combobox", { name: "Scope" }).click();
    await page.getByRole("option", { name: "Berlin" }).click();
    await expect(page.getByText("Editing the Berlin layer")).toBeVisible();

    // Editing the company layer saves only the layer; the tenant theme is untouched.
    await page.getByLabel("sidebar light value (hex or {alias})").fill("#202020");
    await page.getByRole("button", { name: "Save theme" }).click();
    await expect
      .poll(() => styleCss(page, "justerp-tenant-theme"), { timeout: 10000 })
      .toContain("--e2e-company-saved:1");

    // Reload: the company cache paints without a round trip.
    await page.reload();
    await expect
      .poll(() => styleCss(page, "justerp-tenant-theme"), { timeout: 10000 })
      .toContain("--e2e-company-saved:1");
    await expect(page.locator("html")).toHaveAttribute("data-brand", "berlin");
  });
});
