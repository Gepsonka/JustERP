/**
 * Kernel language end to end (issue 254, slice 1): a user signs in with a
 * cached language, the shell and profile render in German and Japanese,
 * the pseudo right-to-left locale sets `dir` without breaking the layout,
 * and the pseudo locale marks every kernel string. Desktop (1280px) and
 * phone (375px) widths, light and dark modes.
 *
 * Hermetic like every other spec: auth, profile, languages, strings,
 * navigation, theme mode and features are stubbed per language; the
 * catalogs under test are the real bundled JSON files.
 */
import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { companyMeta, companyRecords } from "../src/test/fixtures.js";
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

interface LanguageBackend {
  language: string;
  themeMode?: "light" | "dark" | "system";
}

/** Backend with a fixed resolved language for `/meta/languages`. */
async function installBackend(page: Page, { language, themeMode = "light" }: LanguageBackend) {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1" }),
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
        { code: "ja", name: "日本語", english_name: "Japanese", direction: "ltr" },
        {
          code: "ar-XB",
          name: "pseudo RTL",
          english_name: "Pseudo (right-to-left)",
          direction: "rtl",
          pseudo: true,
        },
      ],
      default_language: null,
      allowed_languages: ["en", "de", "ja", "ar-XB"],
      current: language,
    }),
  );
  await page.route("**/api/v1/meta/strings**", async (route) =>
    json(route, 200, { language, strings: {} }),
  );
  await page.route("**/api/v1/meta/theme/mode", async (route) =>
    json(route, 200, { mode: themeMode }),
  );
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [
        { section: "Sales", label: "Customers", path: "/app/crm.Customer", icon: "Users" },
      ],
    }),
  );
  // Default post-sign-in landing (`/app/core.Company`, issue #306):
  // stubbed so the first German test lands here and proves the
  // user-menu navigation to the profile. Other tests skip it via
  // `?next=/app/profile`. The list falls back to synthesized columns;
  // kanban/calendar 404s resolve to "list only" in the view switcher.
  await page.route("**/api/v1/meta/core.Company", async (route) => json(route, 200, companyMeta));
  await page.route("**/api/v1/meta/core.Company/views/**", async (route) =>
    json(route, 404, { title: "not found" }),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/resource/core.Company",
    async (route) => json(route, 200, { items: companyRecords, next_cursor: null }),
  );
  await stubFeatureVerdicts(page);
  await stubFrontendModulesEmpty(page);
  await stubBrandingEmpty(page);
  await stubTenantThemeDefault(page);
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
async function gotoLogin(
  page: Page,
  language: string,
  next: string | null = "/app/profile",
): Promise<void> {
  await page.addInitScript((cached) => {
    window.localStorage.setItem("justerp-language", cached);
  }, language);
  // Most tests land on the stubbed profile page after sign-in (issue
  // #306): the default landing (`/app/core.Company`) has no hermetic
  // backend here and would fall through to a real server and 401 the
  // fake token. The first German test lands on the default instead so
  // the user-menu navigation to the profile stays proven.
  await page.goto(next === null ? "/login" : `/login?next=${encodeURIComponent(next)}`);
}

async function signIn(page: Page, submitName?: string | RegExp): Promise<void> {
  // Type-based locators: labels are translated, input types are not.
  await page.locator('input[type="email"]').fill("test@example.com");
  await page.locator('input[type="password"]').fill("secret");
  const submit =
    submitName === undefined
      ? page.locator('form button[type="submit"]')
      : page.getByRole("button", { name: submitName });
  await submit.click();
  await page.waitForURL(/\/app\//);
}

test.describe("german shell and profile", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("sign-in, navigation chrome and profile render in German", async ({ page }) => {
    await installBackend(page, { language: "de" });
    await gotoLogin(page, "de", null);

    // The cached pre-auth language paints the sign-in page immediately.
    await expect(page.getByRole("heading", { name: "Bei JustERP anmelden" })).toBeVisible();
    await signIn(page, "Anmelden");

    // Shell chrome follows: rail, user menu and profile page.
    await expect(page.getByRole("link", { name: "Start" }).first()).toBeVisible();
    await page.getByRole("button", { name: /Benutzermenü/ }).click();
    await expect(page.getByRole("menuitem", { name: "Profil" })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: "Abmelden" })).toBeVisible();
    await page.getByRole("menuitem", { name: "Profil" }).click();
    await expect(page.getByRole("heading", { name: "Dein Profil" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Profil speichern" })).toBeVisible();
    await expect(page.getByLabel("Sprache")).toHaveValue("de");
    await expect(page.getByText(/Letzte Anmeldung:/)).toBeVisible();
    // Locale-aware date rendering, not the raw ISO string.
    await expect(page.getByText("2026")).toBeVisible();
  });

  test("dark mode keeps the translated profile readable", async ({ page }) => {
    await installBackend(page, { language: "de", themeMode: "dark" });
    await gotoLogin(page, "de");
    await signIn(page, "Anmelden");
    await expect
      .poll(async () => page.evaluate(() => document.documentElement.dataset.theme), {
        timeout: 5000,
      })
      .toBe("dark");
    await page.goto("/app/profile");
    await expect(page.getByRole("heading", { name: "Dein Profil" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Profil speichern" })).toBeVisible();
  });
});

test.describe("japanese profile", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("switching to Japanese on the phone renders the profile in Japanese", async ({ page }) => {
    await installBackend(page, { language: "de" });
    await gotoLogin(page, "de");
    await signIn(page, "Anmelden");
    await page.goto("/app/profile");
    await expect(page.getByRole("heading", { name: "Dein Profil" })).toBeVisible();

    // The switcher persists through the profile API and swaps the UI.
    await page.getByLabel("Sprache").selectOption("ja");
    await expect(page.getByRole("heading", { name: "あなたのプロフィール" })).toBeVisible();
    await expect(page.getByRole("button", { name: "プロフィールを保存" })).toBeVisible();
    await expect.poll(async () => page.evaluate(() => document.documentElement.lang)).toBe("ja");
    // No horizontal overflow on the phone layout.
    const overflow = await page.evaluate(() => ({
      scroll: document.documentElement.scrollWidth,
      inner: window.innerWidth,
    }));
    expect(overflow.scroll).toBeLessThanOrEqual(overflow.inner);
  });
});

test.describe("pseudo locales", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("en-XA marks every kernel string on the converted screens", async ({ page }) => {
    await installBackend(page, { language: "en-XA" });
    await gotoLogin(page, "en-XA");
    // Accented, expanded, bracketed: any untranslated chrome stands out.
    await expect(page.getByRole("heading", { name: /⟦.*⟧/ })).toBeVisible();
    await signIn(page);
    await page.goto("/app/profile");
    await expect(page.getByRole("heading", { name: /⟦.*⟧/ })).toBeVisible();
    await expect(page.getByRole("button", { name: /⟦.*⟧/ }).first()).toBeVisible();
  });

  test("ar-XB sets rtl and keeps the phone layout inside the viewport", async ({ page }) => {
    await installBackend(page, { language: "ar-XB" });
    await gotoLogin(page, "ar-XB");
    await page.setViewportSize({ width: 375, height: 812 });
    await signIn(page);
    await expect.poll(async () => page.evaluate(() => document.documentElement.dir)).toBe("rtl");
    await page.goto("/app/profile");
    // The profile content renders translated (right-to-left pseudo strings carry U+202B), never as raw message
    // keys: a key is far wider than any translation and would fail the overflow check below on a slow first paint.
    await expect(page.getByRole("heading").first()).toHaveText(/\u202b/);
    const overflow = await page.evaluate(() => ({
      scroll: document.documentElement.scrollWidth,
      inner: window.innerWidth,
    }));
    expect(overflow.scroll).toBeLessThanOrEqual(overflow.inner + 1);
  });
});
