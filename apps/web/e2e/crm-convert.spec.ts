import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { KERNEL_FEATURES_ON, stubFeatureVerdicts } from "./fixtures.js";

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

const ENTITY = "crm.Lead";
const DOC = "lead-1";

const leadMeta = {
  key: "crm.Lead",
  module: "crm",
  table: "crm.lead",
  label: "Lead",
  title_field: "lead_name",
  search_fields: ["lead_name", "company", "email"],
  metadata_version: 1,
  fields: [
    { name: "lead_name", type: "data", label: "Name", required: true, in_list_view: true },
    { name: "company", type: "data", label: "Company", in_list_view: true },
    { name: "email", type: "data", label: "Email" },
    { name: "status", type: "select", label: "Status", options: { choices: ["New"] } },
  ],
  views: {},
};

const leadFormView = {
  key: "crm.Lead.form",
  view_type: "form",
  layout: [
    {
      tab: { id: "tab_details", label: "Details" },
      children: [
        {
          section: { id: "sec_main", label: "Main", columns: 2 },
          children: [
            { field: { id: "f_lead_name", field: "lead_name" } },
            { field: { id: "f_company", field: "company" } },
          ],
        },
      ],
    },
  ],
};

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function leadDoc(converted: boolean): Record<string, unknown> {
  return {
    id: DOC,
    name: "LEAD-00001",
    lead_name: "Ada Lovelace",
    company: "Analytical Engines",
    email: null,
    phone: null,
    status: converted ? "Qualified" : "New",
    converted_opportunity: converted ? "opp-1" : null,
    converted_customer: converted ? "cust-1" : null,
    converted_contact: converted ? "cont-1" : null,
    version: 1,
  };
}

/** Hermetic backend: sign-in plus metadata, the lead form and the convert route. */
async function installBackend(page: Page, converted: boolean): Promise<void> {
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
  await page.route("**/api/v1/shares**", async (route) => json(route, 200, []));
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [{ section: "Sales", label: "Leads", path: "/app/crm.Lead" }],
      });
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, leadFormView);
    return json(route, 200, leadMeta);
  });

  // Generic fallback first: Playwright gives precedence to the most
  // recently registered matching route, so specific routes below win.
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  await page.route(`**/api/v1/resource/${ENTITY}/${DOC}`, async (route) =>
    json(route, 200, leadDoc(converted)),
  );
  await page.route("**/api/v1/m/crm/leads/lead-1/convert", async (route) => {
    if (converted) {
      return json(route, 409, {
        type: "conflict",
        title: "crm.Lead LEAD-00001 is already converted to opportunity opp-1",
      });
    }
    return json(route, 201, {
      lead: { id: "lead-1", name: "LEAD-00001" },
      opportunity: { id: "opp-1", name: "OPP-00001" },
      customer: { id: "cust-1", name: "CUST-00001" },
      contact: { id: "cont-1", name: "CONT-00001" },
    });
  });
  // The Activity panel mounts on every record form; feed it the
  // documented empty shapes (later registrations win over the catch-all).
  await stubEmptyActivity(page);
  // Renderer-gated controls (§9.12): kernel flags plus the conversion
  // feature, so the Convert button renders for this tenant.
  await stubFeatureVerdicts(page, [
    ...KERNEL_FEATURES_ON,
    { id: "crm.lead_conversion", available: true, provider: "crm" },
  ]);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

const VIEWPORTS = [1280, 375] as const;
const SCHEMES = ["light", "dark"] as const;

for (const width of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`lead conversion at ${width}px in ${scheme}`, () => {
      test.use({ viewport: { width, height: 812 }, colorScheme: scheme });

      test("converts the lead and reports the created opportunity", async ({ page }) => {
        await installBackend(page, false);
        await signIn(page);
        await page.goto(`/app/${ENTITY}/${DOC}`);

        await expect(page.getByRole("heading", { name: "Ada Lovelace" })).toBeVisible();
        await expect(page.getByRole("button", { name: "Convert to opportunity" })).toBeVisible();

        await page.getByRole("button", { name: "Convert to opportunity" }).click();
        await expect(page.getByText(/OPP-00001/)).toBeVisible();
      });

      test("shows the converted state without a button", async ({ page }) => {
        await installBackend(page, true);
        await signIn(page);
        await page.goto(`/app/${ENTITY}/${DOC}`);

        await expect(page.getByText(/already converted/)).toBeVisible();
        await expect(page.getByRole("button", { name: "Convert to opportunity" })).toHaveCount(0);
      });
    });
  }
}
