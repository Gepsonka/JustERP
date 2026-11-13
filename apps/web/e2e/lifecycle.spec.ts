import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { stubEmptyActivity } from "./activity-stubs.js";

const ENTITY = "test.Order";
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

const META = {
  key: ENTITY,
  module: "test",
  table: "test.order",
  label: "Order",
  title_field: "customer_name",
  search_fields: ["customer_name"],
  metadata_version: 1,
  is_submittable: true,
  fields: [
    {
      name: "customer_name",
      type: "data",
      label: "Customer name",
      required: true,
      in_list_view: true,
    },
    { name: "phone", type: "data", label: "Phone", allow_on_submit: true },
    { name: "notes", type: "text", label: "Notes" },
  ],
  views: {},
};

const FORM_VIEW = {
  key: `${ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main", columns: 2 },
      children: [
        { field: { id: "f_customer_name", field: "customer_name" } },
        { field: { id: "f_phone", field: "phone" } },
      ],
    },
    {
      section: { id: "sec_notes", label: "Notes", columns: 1 },
      children: [{ field: { id: "f_notes", field: "notes" } }],
    },
  ],
};

const LIST_VIEW = {
  key: `${ENTITY}.list`,
  view_type: "list",
  layout: [
    {
      table: { id: "tbl", default_sort_field: "modified_at", default_sort_direction: "desc" },
      children: [
        { column: { id: "c_name", field: "customer_name" } },
        { column: { id: "c_phone", field: "phone" } },
      ],
    },
  ],
};

interface FakeState {
  records: Record<string, unknown>[];
  comments: Record<string, unknown>[];
  actions: { action: string; key: string | null }[];
  /** Fail the next action with 409 after applying a server-side change. */
  conflictOnce: boolean;
}

function freshState(): FakeState {
  return {
    records: [
      {
        id: "rec-draft",
        name: "ORD-00001",
        customer_name: "Acme",
        phone: "555-0100",
        notes: "Leave at the door.",
        docstatus: 0,
        version: 2,
      },
      {
        id: "rec-sub",
        name: "ORD-00002",
        customer_name: "Globex",
        phone: "555-0200",
        notes: "",
        docstatus: 1,
        version: 3,
      },
      {
        id: "rec-can",
        name: "ORD-00003",
        customer_name: "Initech",
        phone: "555-0300",
        notes: "",
        docstatus: 2,
        version: 4,
      },
    ],
    comments: [],
    actions: [],
    conflictOnce: false,
  };
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/** Fully mocked backend: Supabase Auth + metadata + resource API. */
async function installBackend(page: Page, state: FakeState): Promise<void> {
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
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  // No `share` right in the hermetic backend: the Share entry stays hidden.
  await page.route("**/api/v1/shares**", async (route) =>
    json(route, 403, { title: "'share' not allowed" }),
  );
  await page.route("**/api/v1/meta/navigation", async (route) =>
    json(route, 200, {
      navigation: [{ section: "Test", label: "Order", path: `/app/${ENTITY}` }],
    }),
  );
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/);
    const entity = match?.[1] ?? "";
    const viewType = match?.[2] ?? null;
    if (entity !== ENTITY) return json(route, 404, { title: "not found" });
    if (viewType === null) return json(route, 200, META);
    if (viewType === "form") return json(route, 200, FORM_VIEW);
    if (viewType === "list") return json(route, 200, LIST_VIEW);
    return json(route, 404, { title: "not found" });
  });

  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(
      /\/api\/v1\/resource\/(.+?)(?:\/([^/]+)(?:\/([^/]+)(?:\/([^/]+))?)?)?$/,
    );
    const entity = match?.[1] ?? "";
    const id = match?.[2] ?? null;
    const sub = match?.[3] ?? null;
    const method = route.request().method();
    if (entity !== ENTITY) return json(route, 404, { title: "not found" });

    if (method === "GET" && id === null) {
      return json(route, 200, { items: state.records, next_cursor: null });
    }
    if (method === "GET" && id !== null && sub === null) {
      const found = state.records.find((record) => record["id"] === id);
      if (found === undefined) return json(route, 404, { title: "not found" });
      return json(route, 200, found);
    }
    if (method === "PATCH" && id !== null && sub === null) {
      const index = state.records.findIndex((record) => record["id"] === id);
      if (index === -1) return json(route, 404, { title: "not found" });
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const current = state.records[index] as Record<string, unknown>;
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
    if (method === "POST" && id !== null && sub === "actions") {
      const action = match?.[4] ?? "";
      const key = await route.request().headerValue("idempotency-key");
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const record = state.records.find((item) => item["id"] === id);
      if (record === undefined) return json(route, 404, { title: "not found" });
      state.actions.push({ action, key });
      if (state.conflictOnce) {
        state.conflictOnce = false;
        record["version"] = (record["version"] as number) + 1;
        return json(route, 409, {
          title: "modified concurrently",
          details: { current_version: record["version"] },
        });
      }
      if (body["version"] !== record["version"]) {
        return json(route, 409, {
          title: "modified concurrently",
          details: { current_version: record["version"] },
        });
      }
      const status = record["docstatus"] as number;
      if (action === "submit" && status === 0) {
        Object.assign(record, { docstatus: 1, version: (record["version"] as number) + 1 });
        return json(route, 200, record);
      }
      if (action === "cancel" && status === 1) {
        Object.assign(record, { docstatus: 2, version: (record["version"] as number) + 1 });
        return json(route, 200, record);
      }
      if (action === "amend" && status === 2) {
        const amended = {
          ...record,
          id: "rec-amended",
          name: `${record["name"]}-1`,
          docstatus: 0,
          version: 1,
        };
        state.records.push(amended);
        return json(route, 200, amended);
      }
      return json(route, 400, { title: `cannot ${action} from this state` });
    }
    if (method === "POST" && id !== null && sub === "comments") {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      state.comments.push(body);
      return json(route, 201, { id: "comment-1", ...body });
    }
    return route.fulfill({ status: 405, body: "" });
  });
  // The realtime socket has no hermetic server: close it instead of
  // letting the shell dial the dummy Supabase URL.
  await page.routeWebSocket("**/realtime/v1/websocket", (socket) => socket.close());
  // The Activity panel mounts on every record form; feed it empty shapes
  // (later registrations win over the resource catch-all).
  await stubEmptyActivity(page);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test.describe("document lifecycle from the generic form", () => {
  test("submits a draft after confirmation", async ({ page }) => {
    const state = freshState();
    await installBackend(page, state);
    await signIn(page);
    await page.goto(`/app/${ENTITY}/rec-draft`);
    await expect(page.getByTitle("Document state: Draft")).toBeVisible();
    await expect(page.getByRole("button", { name: "Submit" }).first()).toBeVisible();

    await page.getByRole("button", { name: "Submit" }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Submit ORD-00001?");

    // The open dialog introduces no axe violations.
    const axe = await new AxeBuilder({ page }).analyze();
    expect(axe.violations).toEqual([]);

    await dialog.getByRole("button", { name: "Submit" }).click();
    await expect(page.getByTitle("Document state: Submitted")).toBeVisible();
    await expect(page.getByText("Submitted.", { exact: true }).first()).toBeVisible();
    expect(state.actions).toEqual([{ action: "submit", key: expect.any(String) }]);
  });

  test("cancels a submitted document with a reason", async ({ page }) => {
    const state = freshState();
    await installBackend(page, state);
    await signIn(page);
    await page.goto(`/app/${ENTITY}/rec-sub`);
    await expect(page.getByTitle("Document state: Submitted")).toBeVisible();

    await page.getByRole("button", { name: "Cancel" }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Cancel ORD-00002?");

    // The open cancel dialog introduces no axe violations either.
    const axe = await new AxeBuilder({ page }).exclude("#vite-error-overlay").analyze();
    expect(axe.violations).toEqual([]);

    await dialog.getByLabel(/Reason/).fill("Duplicate order");
    await dialog.getByRole("button", { name: "Cancel document" }).click();

    await expect(page.getByTitle("Document state: Cancelled")).toBeVisible();
    await expect(page.getByText("Cancelled.", { exact: true }).first()).toBeVisible();
    await expect.poll(() => state.comments.length, { timeout: 5000 }).toBe(1);
    expect(state.comments).toEqual([{ body: "Duplicate order" }]);
  });

  test("recovers from a stale version with Reload", async ({ page }) => {
    const state = freshState();
    state.conflictOnce = true;
    await installBackend(page, state);
    await signIn(page);
    await page.goto(`/app/${ENTITY}/rec-draft`);
    await expect(page.getByTitle("Document state: Draft")).toBeVisible();

    await page.getByRole("button", { name: "Submit" }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Submit ORD-00001?");
    await dialog.getByRole("button", { name: "Submit" }).click();

    const banner = page.getByRole("alertdialog", { name: /changed by someone else/i });
    await expect(banner).toBeVisible();
    await expect(page.getByTitle("Document state: Draft")).toBeVisible();
    await banner.getByRole("button", { name: "Reload" }).click();
    await expect(banner).not.toBeVisible();

    // The reloaded version submits cleanly.
    await page.getByRole("button", { name: "Submit" }).first().click();
    await expect(page.getByRole("dialog")).toContainText("Submit ORD-00001?");
    await page.getByRole("dialog").getByRole("button", { name: "Submit" }).click();
    await expect(page.getByTitle("Document state: Submitted")).toBeVisible();
    expect(state.actions).toHaveLength(2);
  });

  test("amends a cancelled document and opens the draft", async ({ page }) => {
    const state = freshState();
    await installBackend(page, state);
    await signIn(page);
    await page.goto(`/app/${ENTITY}/rec-can`);
    await expect(page.getByTitle("Document state: Cancelled")).toBeVisible();
    // Cancelled documents render read-only until amended.
    await expect(page.getByRole("button", { name: "Save" })).toBeDisabled();

    await page.getByRole("button", { name: "Amend" }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Amend ORD-00003?");
    await dialog.getByRole("button", { name: "Create amendment" }).click();

    await expect(page.getByText("Amendment created.", { exact: true }).first()).toBeVisible();
    await page.waitForURL(/\/app\/test\.Order\/rec-amended/);
    await expect(page.getByTitle("Document state: Draft")).toBeVisible();
  });

  test("submits from the mobile action menu", async ({ page }) => {
    const state = freshState();
    await installBackend(page, state);
    await page.setViewportSize({ width: 375, height: 800 });
    await signIn(page);
    await page.goto(`/app/${ENTITY}/rec-draft`);
    await expect(page.getByTitle("Document state: Draft")).toBeVisible();

    // Narrow screens collapse the actions into the "Document actions" menu.
    await expect(page.getByRole("button", { name: "Document actions" })).toBeVisible();
    await page.getByRole("button", { name: "Document actions" }).click();
    await page.getByRole("menuitem", { name: "Submit" }).click();

    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Submit ORD-00001?");
    await dialog.getByRole("button", { name: "Submit" }).click();
    await expect(page.getByTitle("Document state: Submitted")).toBeVisible();
    expect(state.actions).toHaveLength(1);
  });
});
