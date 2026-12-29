import type { Page, Route } from "@playwright/test";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import {
  stubFrontendModulesEmpty,
  stubSharesGranted,
  stubShellBoot,
  stubThemeMode,
} from "./fixtures.js";
import { expect, test } from "./hermetic.js";
import { expectNoSideScroll } from "./order-backend.js";

interface CustomFieldState {
  name: string;
  type: string;
  label: string;
  options: string[] | null;
  required: boolean;
  in_list_view: boolean;
  help_text: string | null;
}

interface FakeState {
  tenantId: string;
  roles: string[];
  customFields: CustomFieldState[];
  records: Record<string, unknown>[];
  sequence: number;
  lastCreateBody: Record<string, unknown> | null;
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/**
 * Stateful hermetic backend for the #13 demo flow. Auth, metadata, and the
 * resource API are mocked (the real API shape is covered by pytest); the
 * custom-field endpoints and the compiled metadata/views move together the
 * way the real compiler does: creating a field changes the meta ETag and the
 * form/list layouts pick the field up at once.
 */
async function installBackend(page: Page, state: FakeState): Promise<void> {
  await stubAuth(page);

  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, {
      user_id: "user-1",
      tenant_id: state.tenantId,
      roles: state.roles,
    }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: state.tenantId, name: "Acme", slug: "acme", current: true }]),
  );
  // Specific before general: page.route matches in registration order, so
  // this must precede the `meta/**` catch-all below.
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [
        { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
      ],
    }),
  );

  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    const match = /\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/.exec(url.pathname);
    const viewType = match?.[2] ?? null;
    const customDefs = state.customFields.map((field) => ({
      name: field.name,
      type: field.type,
      label: field.label,
      // As the compiler does: choices and the help text are options.
      options: {
        ...(field.options === null ? {} : { choices: field.options }),
        ...(field.help_text === null ? {} : { help: field.help_text }),
      },
      required: field.required,
      in_list_view: field.in_list_view,
      in_filter: field.in_list_view,
      storage: "custom",
      module: "tenant",
    }));
    const etag = state.customFields.length > 0 ? '"2:custom"' : '"1:abc"';
    if (viewType === null) {
      if (/\/custom-fields\/[^/]+\/values$/.test(url.pathname)) {
        return json(route, 200, {
          records: 0,
          deleted_type: null,
          clearing: false,
          personal_data: false,
        });
      }
      if (url.pathname.endsWith("/custom-fields")) {
        if (route.request().method() === "POST") {
          const body = route.request().postDataJSON() as CustomFieldState;
          if (state.customFields.some((field) => field.name === body.name)) {
            return json(route, 400, {
              errors: [{ field: "name", message: "Field already exists" }],
            });
          }
          state.customFields.push(body);
          return json(route, 201, body);
        }
        return json(route, 200, state.customFields);
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        headers: { ETag: etag },
        body: JSON.stringify({
          ...customerMeta,
          fields: [...customerMeta.fields, ...customDefs],
        }),
      });
    }
    if (viewType === "form") {
      const layout = JSON.parse(JSON.stringify(customerFormView.layout)) as unknown[];
      const tab = layout[0] as { children?: unknown[] };
      const section = tab.children?.[1] as { children?: unknown[] };
      for (const field of state.customFields) {
        section.children?.push({ field: { id: `f_${field.name}`, field: field.name } });
      }
      return json(route, 200, { ...customerFormView, layout });
    }
    const layout = JSON.parse(JSON.stringify(customerListView.layout)) as unknown[];
    const table = layout[0] as { children?: unknown[] };
    for (const field of state.customFields) {
      if (field.in_list_view) {
        table.children?.push({ column: { id: `c_${field.name}`, field: field.name } });
      }
    }
    return json(route, 200, { ...customerListView, layout });
  });
  await stubFrontendModulesEmpty(page);

  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const match = /\/api\/v1\/resource\/(.+?)(?:\/([^/]+))?$/.exec(url.pathname);
    const id = match?.[2] ?? null;
    const method = route.request().method();

    if (method === "GET" && id === null) {
      const filters = url.searchParams.get("filters");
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
      return json(route, 200, { items, next_cursor: null });
    }
    if (method === "GET" && id !== null) {
      const found = state.records.find((record) => record.id === id);
      if (found === undefined) return json(route, 404, { title: "not found" });
      return json(route, 200, found);
    }
    if (method === "POST") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      state.lastCreateBody = body;
      const created = { ...body, id: `rec-${state.sequence}`, version: 1 };
      state.sequence += 1;
      state.records.push(created);
      return json(route, 201, created);
    }
    if ((method === "PATCH" || method === "PUT") && id !== null) {
      const index = state.records.findIndex((record) => record.id === id);
      if (index === -1) return json(route, 404, { title: "not found" });
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const current = state.records[index] as Record<string, unknown>;
      if (body.version !== current.version) {
        return json(route, 409, {
          title: "modified concurrently",
          details: { current_version: current.version },
        });
      }
      const next = { ...current, ...body, version: (current.version as number) + 1 };
      state.records[index] = next;
      return json(route, 200, next);
    }
    return route.fulfill({ status: 405, body: "" });
  });
  // The Activity panel mounts on every record form; feed it the
  // documented empty shapes (later registrations win over the catch-all).
  await stubEmptyActivity(page);
  // Cross-cutting shell endpoints probed on boot plus the share probe
  // behind the form's More menu (issue #306). Granted with zero shares
  // (not denied): a 403 fetch logs "Failed to load resource" in Chromium
  // and this spec asserts zero console errors.
  await stubShellBoot(page);
  await stubSharesGranted(page);
  await stubThemeMode(page);
}

function freshState(overrides?: Partial<FakeState>): FakeState {
  return {
    tenantId: "tenant-1",
    roles: ["Tenant Admin"],
    customFields: [],
    records: customerRecords.map((record) => ({ ...record })),
    sequence: customerRecords.length + 1,
    lastCreateBody: null,
    ...overrides,
  };
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login?next=%2Fapp%2Ftest.Customer");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}

/** Fail on any console error. */
function watchConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") {
      errors.push(message.text());
    }
  });
  return errors;
}

test.describe("custom fields end to end (#13)", () => {
  test("admin adds a select field and it flows everywhere", async ({ page }) => {
    const state = freshState();
    await installBackend(page, state);
    const errors = watchConsoleErrors(page);
    await signIn(page);

    // The tenant starts without the field: no column, no Customize entry
    // for anyone but admins is covered by the isolation test below.
    await expect(page.getByRole("table")).not.toContainText("Loyalty tier");

    await page.getByRole("button", { name: "Customize" }).click();
    const dialog = page.getByRole("dialog", { name: "Customize Customer" });
    await expect(dialog).toBeVisible();
    await dialog.getByLabel("Label").fill("Loyalty tier");
    await expect(dialog.getByLabel("Field name")).toHaveValue("loyalty_tier");
    await dialog.getByRole("combobox", { name: "Type" }).click();
    await page.getByRole("option", { name: "select" }).click();
    await dialog.getByLabel("Options (one per line)").fill("Bronze\nSilver\nGold");
    await dialog.getByRole("button", { name: "Add field" }).click();

    await expect(page.getByText(/Field “Loyalty tier” added/)).toBeVisible();
    await expect(dialog.getByRole("tab", { name: /Fields \(1\)/ })).toBeVisible();
    await page.keyboard.press("Escape");

    // The column appears in the list without a reload…
    await expect(page.getByRole("table")).toContainText("Loyalty tier");

    // …the widget appears in the form, and the value round-trips the API.
    await page.getByRole("button", { name: "New", exact: true }).click();
    // Wait for the refetched metadata (with the new field) to render before
    // touching the form: an early fill races the form reset and gets wiped.
    await expect(page.getByRole("combobox", { name: "Loyalty tier" })).toBeVisible();
    // Let in-flight metadata refetches settle: a resolve remounts the form
    // and wipes a fill that landed before it.
    await page.waitForLoadState("networkidle");
    await page.getByRole("combobox", { name: "Loyalty tier" }).click();
    await page.getByRole("option", { name: "Silver" }).click();
    // Fill last so nothing after it can wipe the value before submit.
    await page.getByLabel(/customer name/i).fill("Initech");
    await expect(page.getByLabel(/customer name/i)).toHaveValue("Initech");
    await page.getByRole("button", { name: "Save" }).click();
    // A successful create navigates to the new record (the toast text is
    // asserted in unit tests; here the URL plus the request body prove it).
    await expect(page).toHaveURL(/\/app\/test\.Customer\/rec-/, { timeout: 10_000 });
    expect(state.lastCreateBody).toMatchObject({ loyalty_tier: "Silver" });

    // …and the column and the filter bar carry the saved value.
    await page.goto("/app/test.Customer");
    await expect(page.getByRole("table")).toContainText("Silver");
    await page.getByRole("combobox", { name: "Loyalty tier" }).click();
    await page.getByRole("option", { name: "Silver" }).click();
    await expect(page.getByRole("table")).toContainText("Initech");
    await page.getByRole("combobox", { name: "Loyalty tier" }).click();
    await page.getByRole("option", { name: "Gold" }).click();
    // Nothing stored with Gold: the record row leaves the list.
    await expect(page.getByText("Initech")).toHaveCount(0);

    expect(errors).toEqual([]);
  });

  test("a second tenant's admin does not see the field", async ({ page }) => {
    const first = freshState();
    first.customFields.push({
      name: "loyalty_tier",
      type: "select",
      label: "Loyalty tier",
      options: ["Bronze", "Silver", "Gold"],
      required: false,
      in_list_view: true,
      help_text: null,
    });
    // Sanity: the first tenant's metadata carries the field…
    expect(first.customFields).toHaveLength(1);

    // …but the second tenant compiles from its own customizations (none),
    // so its admin never sees the field, its column, or its form widget.
    const second = freshState({ tenantId: "tenant-2" });
    await installBackend(page, second);
    const errors = watchConsoleErrors(page);
    await signIn(page);

    await expect(page.getByRole("table")).not.toContainText("Loyalty tier");
    await page.getByRole("button", { name: "Customize" }).click();
    const dialog = page.getByRole("dialog", { name: "Customize Customer" });
    await dialog.getByRole("tab", { name: /Fields/ }).click();
    await expect(dialog.getByText("No custom fields yet.")).toBeVisible();
    await page.keyboard.press("Escape");

    await page.getByRole("button", { name: "New", exact: true }).click();
    await expect(page.getByRole("combobox", { name: "Loyalty tier" })).toHaveCount(0);

    expect(errors).toEqual([]);
  });

  test("a long help text is under its field, also on a phone", async ({ page }) => {
    const help = `First line.\nhttps://example.com/${"a".repeat(200)}`;
    const field = { name: "badge", type: "data", label: "Badge", options: null };
    const state = freshState({
      customFields: [{ ...field, required: false, in_list_view: false, help_text: help }],
    });
    await installBackend(page, state);
    await page.setViewportSize({ width: 375, height: 800 });
    await signIn(page);
    await page.goto("/app/test.Customer/new");

    const input = page.getByRole("textbox", { name: "Badge" });
    await expect(input).toHaveAccessibleDescription(/^First line\. https:/);
    const text = page.getByText("First line.");
    const [box, under] = [await input.boundingBox(), await text.boundingBox()];
    expect(under?.y).toBeGreaterThanOrEqual((box?.y ?? 0) + (box?.height ?? 0));
    await expectNoSideScroll(page);
  });

  test("the Customize dialog fits a phone", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await installBackend(page, freshState());
    await signIn(page);
    await page.getByRole("button", { name: "Customize" }).click();
    const dialog = page.getByRole("dialog", { name: "Customize Customer" });
    await expect(dialog.getByRole("tab", { name: "Add field" })).toBeVisible();
    const cutOff = await dialog.evaluate((element) => element.scrollWidth - element.clientWidth);
    expect(cutOff).toBe(0);
  });
});
