import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubFeatureVerdicts } from "./fixtures.js";

/**
 * Print format editor e2e (issue #51): the module frontend edits a
 * template, previews it in a sandboxed iframe, and saves it back —
 * at desktop and mobile widths, in light and dark modes, against a
 * fully mocked backend (the real API shape is covered by pytest).
 */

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

interface EditorState {
  template: string;
  title: string;
  patched: { template?: string; title?: string }[];
  previewed: number;
}

const FORMAT = {
  id: "fmt-1",
  name: "PRINTF-Std",
  entity: "crm.Customer",
  title: "Standard Customer",
  template: "<h1>{{ doc.customer_name }}</h1>",
  header_html: "",
  footer_html: "",
  paper_size: "A4",
  orientation: "portrait",
  margin_top_mm: 15,
  margin_bottom_mm: 15,
  margin_left_mm: 15,
  margin_right_mm: 15,
  is_default: true,
  disabled: false,
  is_system: true,
  template_version: 1,
};

function freshState(): EditorState {
  return { template: FORMAT.template, title: FORMAT.title, patched: [], previewed: 0 };
}

async function installBackend(page: Page, state: EditorState): Promise<void> {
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
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [
        {
          section: "Administration",
          label: "Print Formats",
          path: "/printing/formats",
          icon: "Printer",
        },
      ],
      enabled_modules: ["core", "crm", "printing"],
    }),
  );
  await stubFeatureVerdicts(page, [
    { id: "views.kanban", available: true, provider: "core" },
    { id: "views.calendar", available: true, provider: "core" },
    { id: "printing.render", available: true, provider: "printing" },
  ]);
  await page.route("**/api/v1/meta/theme/mode", async (route) =>
    json(route, 200, { mode: "system" }),
  );
  await page.route("**/api/v1/meta/theme", async (route) =>
    json(route, 200, {
      id: "justerp",
      name: "JustERP",
      override: null,
      css: ":root{--e2e-default:1;}",
      etag: '"e2e-default"',
    }),
  );
  await page.route("**/api/v1/meta/**", async (route) =>
    json(route, 404, { errors: [{ field: "", message: "Not found" }] }),
  );
  // Playwright matches the most recently registered route first, so the
  // printing routes register AFTER the meta catch-all above.
  await page.route("**/api/v1/m/printing/formats/fields**", async (route) =>
    json(route, 200, [{ name: "customer_name", label: "Customer name", type: "data" }]),
  );
  await page.route("**/api/v1/m/printing/formats/fmt-1/preview", async (route) => {
    state.previewed += 1;
    return json(route, 200, {
      html: `<h1>Acme</h1><!-- ${state.previewed} -->`,
      content_security_policy: "default-src 'none'",
    });
  });
  await page.route("**/api/v1/m/printing/formats/fmt-1/versions", async (route) =>
    json(route, 200, []),
  );
  // Module navigation entries are not under `/app/`, so the shell's record
  // breadcrumb probes this non-entity path. 404 keeps the generic crumb.
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 404, { title: "not an entity record" }),
  );
  await page.route("**/api/v1/m/printing/formats/fmt-1", async (route) => {
    const method = route.request().method();
    if (method === "PATCH") {
      const body = route.request().postDataJSON() as { template?: string; title?: string };
      if (body.template !== undefined) state.template = body.template;
      if (body.title !== undefined) state.title = body.title;
      state.patched.push(body);
      return json(route, 200, { ...FORMAT, template: state.template, title: state.title });
    }
    return json(route, 200, { ...FORMAT, template: state.template, title: state.title });
  });
  await stubEmptyActivity(page);
}

async function signIn(page: Page): Promise<void> {
  // Module pages live outside `/app/` (the shell mounts them for enabled
  // modules), so this helper waits for the editor instead of `/app/`.
  await page.goto("/login?next=%2Fprinting%2Fformats%2Ffmt-1");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /Standard Customer/ })).toBeVisible();
}

async function editorFlow(page: Page, state: EditorState): Promise<void> {
  await installBackend(page, state);
  await signIn(page);

  const template = page.getByLabel("Jinja HTML template");
  await expect(template).toHaveValue("<h1>{{ doc.customer_name }}</h1>");

  // The variable picker inserts at the caret.
  await page.getByRole("button", { name: "customer_name" }).click();
  await expect(template).toHaveValue("<h1>{{ doc.customer_name }}</h1>{{ doc.customer_name }}");

  // The debounced preview lands in a sandboxed iframe.
  const frame = page.frameLocator('iframe[title="Print preview"]');
  await expect(frame.locator("h1")).toContainText("Acme");
  const sandbox = await page.getByTitle("Print preview").getAttribute("sandbox");
  expect(sandbox).toBe("");

  // Saving PATCHes the format and shows the confirmation.
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText(/Saved at/)).toBeVisible();
  expect(state.patched.length).toBeGreaterThanOrEqual(1);
  expect(state.patched[state.patched.length - 1]?.["template"]).toContain(
    "{{ doc.customer_name }}",
  );
}

test.describe("print format editor, desktop 1280", () => {
  test.use({ viewport: { width: 1280, height: 800 }, colorScheme: "light" });
  test("edits, previews and saves (light)", async ({ page }) => {
    await editorFlow(page, freshState());
  });
});

test.describe("print format editor, desktop 1280 dark", () => {
  test.use({ viewport: { width: 1280, height: 800 }, colorScheme: "dark" });
  test("edits, previews and saves (dark)", async ({ page }) => {
    await editorFlow(page, freshState());
  });
});

test.describe("print format editor, mobile 375", () => {
  test.use({ viewport: { width: 375, height: 667 }, colorScheme: "light" });
  test("edits, previews and saves (light)", async ({ page }) => {
    await editorFlow(page, freshState());
  });
});

test.describe("print format editor, mobile 375 dark", () => {
  test.use({ viewport: { width: 375, height: 667 }, colorScheme: "dark" });
  test("edits, previews and saves (dark)", async ({ page }) => {
    await editorFlow(page, freshState());
  });
});
