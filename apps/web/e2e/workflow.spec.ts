import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";

const ENTITY = "test.Customer";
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

const WORKFLOW = {
  workflow: "Customer Approval",
  entity: ENTITY,
  state_field: "workflow_state",
  initial_state: "Draft",
  states: [
    { name: "Draft", docstatus: 0, edit_roles: ["Sales User", "Sales Manager"] },
    { name: "Pending Approval", docstatus: 0, edit_roles: [], read_only: ["notes"] },
    { name: "Approved", docstatus: 1, style: "success" },
  ],
  transitions: [
    {
      name: "Submit for Approval",
      from: "Draft",
      to: "Pending Approval",
      roles: ["Sales User", "Sales Manager"],
    },
    {
      name: "Approve",
      from: "Pending Approval",
      to: "Approved",
      roles: ["Sales Manager"],
    },
    {
      name: "Reject",
      from: "Pending Approval",
      to: "Draft",
      roles: ["Sales Manager"],
      require_comment: true,
    },
  ],
};

interface FakeState {
  tenantId: string;
  roles: string[];
  records: Record<string, unknown>[];
  workflow: Record<string, unknown> | null;
  workflowCustomized: boolean;
  puts: number;
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function stateOf(record: Record<string, unknown>): string {
  const value = record["workflow_state"];
  return typeof value === "string" ? value : "Draft";
}

/**
 * Hermetic backend for the #44 flow: auth, metadata (with the compiled
 * workflow), the resource API with workflow actions, comments, and the
 * tenant workflow endpoints. Everything the shell reads is stubbed; the
 * real API shape is covered by pytest.
 */
async function installBackend(page: Page, state: FakeState): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );

  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: state.tenantId, roles: state.roles }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: state.tenantId, name: "Acme", slug: "acme", current: true }]),
  );

  const navigationBody = {
    navigation: [
      { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
    ],
  };

  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();
    if (path === "/api/v1/meta/navigation") return json(route, 200, navigationBody);
    if (path === `/api/v1/meta/${ENTITY}/customizations/preview` && method === "POST") {
      const body = route.request().postDataJSON() as { kind: string; workflow?: unknown };
      if (body.kind !== "workflow" || body.workflow === undefined) {
        return json(route, 400, { title: "unsupported" });
      }
      return json(route, 200, {
        kind: "workflow",
        workflow: body.workflow,
        base: WORKFLOW,
        ceiling: "ok",
      });
    }
    if (path === `/api/v1/meta/${ENTITY}/workflow`) {
      if (method === "GET") {
        return json(route, 200, {
          entity: ENTITY,
          workflow: state.workflow,
          base: WORKFLOW,
          customized: state.workflowCustomized,
          orphaned: false,
          orphan_reason: null,
        });
      }
      if (method === "PUT") {
        const body = route.request().postDataJSON() as Record<string, unknown>;
        state.workflow = { workflow: "Customer Approval", entity: ENTITY, ...body } as Record<
          string,
          unknown
        >;
        state.workflowCustomized = true;
        state.puts += 1;
        return json(route, 200, {
          entity: ENTITY,
          workflow: state.workflow,
          base: WORKFLOW,
          customized: true,
          orphaned: false,
          orphan_reason: null,
        });
      }
      if (method === "DELETE") {
        state.workflow = clone(WORKFLOW);
        state.workflowCustomized = false;
        return route.fulfill({ status: 204, body: "" });
      }
    }
    const match = path.match(/\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/);
    const viewType = match?.[2] ?? null;
    const etag = state.workflowCustomized ? '"2:wf"' : '"1:abc"';
    if (viewType === null) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        headers: { ETag: etag },
        body: JSON.stringify({ ...customerMeta, workflow: state.workflow }),
      });
    }
    if (viewType === "form") return json(route, 200, customerFormView);
    return json(route, 200, customerListView);
  });

  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(
      /\/api\/v1\/resource\/(.+?)(?:\/([^/]+)(?:\/actions\/(.+))?)?$/,
    );
    const id = match?.[2] !== undefined ? decodeURIComponent(match[2]) : null;
    const action = match?.[3] !== undefined ? decodeURIComponent(match[3]) : null;
    const method = route.request().method();
    if (method === "GET" && id === null) {
      return json(route, 200, { items: state.records, next_cursor: null });
    }
    if (id !== null) {
      const record = state.records.find((item) => item["id"] === id);
      if (record === undefined) return json(route, 404, { title: "not found" });
      if (method === "GET") return json(route, 200, record);
      if (method === "POST" && action !== null) {
        const body = route.request().postDataJSON() as { version?: unknown; comment?: unknown };
        if (body.version !== record["version"]) {
          return json(route, 409, {
            title: "modified concurrently",
            details: { current_version: record["version"] },
          });
        }
        const transitions = (state.workflow?.["transitions"] ?? []) as Record<string, unknown>[];
        const transition = transitions.find((item) => item["name"] === action);
        if (transition === undefined || transition["from"] !== stateOf(record)) {
          return json(route, 404, { title: "unknown action" });
        }
        if (transition["require_comment"] === true && body.comment === undefined) {
          return json(route, 400, {
            title: "needs a comment",
            errors: [{ field: "comment", message: "required" }],
          });
        }
        record["workflow_state"] = transition["to"];
        record["version"] = Number(record["version"]) + 1;
        return json(route, 200, record);
      }
    }
    return route.fulfill({ status: 405, body: "" });
  });
  await stubEmptyActivity(page);
  // The form's Share entry probes the right; deny it so nothing bypasses
  // to the dev server (a 500 would fail the console-error assertion).
  await page.route("**/api/v1/shares**", async (route) => json(route, 200, []));
}

function freshState(roles: string[]): FakeState {
  return {
    tenantId: "tenant-1",
    roles,
    records: customerRecords
      .slice(0, 1)
      .map((record) => ({ ...record, workflow_state: "Draft", version: 3 })),
    workflow: clone(WORKFLOW),
    workflowCustomized: false,
    puts: 0,
  };
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login?next=%2Fapp%2Ftest.Customer%2Frec-1");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
  await expect(
    page.getByRole("button", { name: "Submit for Approval", exact: true }),
  ).toBeVisible();
}

/** Fail on any console error except a refused realtime connection (no stack). */
function watchConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      errors.push(message.text());
    }
  });
  return errors;
}

test.describe("workflow transitions end to end (#44)", () => {
  async function runTransitionFlow(
    page: Page,
    width: number,
    scheme: "light" | "dark",
  ): Promise<void> {
    await page.setViewportSize({ width, height: 800 });
    await page.emulateMedia({ colorScheme: scheme });
    const state = freshState(["Sales User", "Sales Manager"]);
    await installBackend(page, state);
    const errors = watchConsoleErrors(page);
    await signIn(page);

    // The state badge carries the workflow style, and only the caller's
    // transitions show as buttons.
    await expect(page.getByText("Draft", { exact: true }).first()).toBeVisible();
    await page.getByRole("button", { name: "Submit for Approval", exact: true }).click();
    await expect(page.getByText("Pending Approval", { exact: true })).toBeVisible();

    // require_comment opens a dialog; confirming runs the transition.
    await page.getByRole("button", { name: "Reject", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Reject" });
    await expect(dialog).toBeVisible();
    await dialog.getByLabel("Comment").fill("Too risky");
    await dialog.getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(page.getByText("Draft", { exact: true }).first()).toBeVisible();

    expect(errors).toEqual([]);
  }

  test("submit then reject with a comment on desktop (light)", async ({ page }) => {
    await runTransitionFlow(page, 1280, "light");
  });

  test("submit then reject with a comment on desktop (dark)", async ({ page }) => {
    await runTransitionFlow(page, 1280, "dark");
  });

  test("submit then reject with a comment on mobile (light)", async ({ page }) => {
    await runTransitionFlow(page, 375, "light");
  });

  test("submit then reject with a comment on mobile (dark)", async ({ page }) => {
    await runTransitionFlow(page, 375, "dark");
  });

  async function runDesignerFlow(page: Page, scheme: "light" | "dark"): Promise<void> {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.emulateMedia({ colorScheme: scheme });
    const state = freshState(["Tenant Admin"]);
    await installBackend(page, state);
    const errors = watchConsoleErrors(page);
    await page.goto("/login?next=%2Fapp%2Fadmin%2Fworkflows%2Ftest.Customer");
    await page.getByLabel(/email/i).fill("test@example.com");
    await page.getByLabel(/password/i).fill("secret");
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.waitForURL(/\/app\//);

    await expect(page.getByRole("heading", { name: "Workflows" })).toBeVisible();
    await expect(page.getByText("States")).toBeVisible();
    // Preview passes the ceiling, Save persists the tenant workflow.
    await page.getByRole("button", { name: "Preview", exact: true }).click();
    await expect(page.getByText("Preview passed the ceiling check.")).toBeVisible();
    await page.getByRole("button", { name: "Save workflow", exact: true }).click();
    await expect(page.getByText("Workflow saved.")).toBeVisible();
    expect(state.puts).toBe(1);

    expect(errors).toEqual([]);
  }

  test("designer previews and saves on desktop (light)", async ({ page }) => {
    await runDesignerFlow(page, "light");
  });

  test("designer previews and saves on desktop (dark)", async ({ page }) => {
    await runDesignerFlow(page, "dark");
  });
});
