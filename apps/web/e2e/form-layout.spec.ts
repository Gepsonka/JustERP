import type { Page, Route } from "@playwright/test";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { expect, test } from "./hermetic.js";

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

interface FakeState {
  tenantId: string;
  roles: string[];
  /** Saved view_patch operations (null = no patch). */
  patchOps: Record<string, unknown>[] | null;
  /** Property overrides by field name. */
  overrides: Record<string, Record<string, unknown>>;
  records: Record<string, unknown>[];
}

type LayoutNode = Record<string, unknown>;
interface ElementNode {
  id: string;
  label?: string;
  hidden?: boolean;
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

/** Collect every field/column element id in a layout tree, in order. */
function elementNodes(
  layout: LayoutNode[],
): { holder: LayoutNode[]; index: number; element: ElementNode }[] {
  const found: { holder: LayoutNode[]; index: number; element: ElementNode }[] = [];
  const walk = (nodes: LayoutNode[]): void => {
    for (const [index, node] of nodes.entries()) {
      if (typeof node.field === "object" && node.field !== null) {
        found.push({ holder: nodes, index, element: node.field as ElementNode });
      }
      for (const child of Object.values(node)) {
        if (Array.isArray(child)) walk(child as LayoutNode[]);
      }
    }
  };
  walk(layout);
  return found;
}

/**
 * Minimal compiler mimic: applies view_patch ops the way the real patch
 * engine does (`move` targets an element id — a section for container
 * moves, an element for `before`/`after` sibling moves).
 */
function applyOps(layout: LayoutNode[], ops: Record<string, unknown>[]): LayoutNode[] {
  const next = clone(layout);
  const findElement = (
    nodes: LayoutNode[],
    id: string,
  ): { holder: LayoutNode[]; index: number } | null => {
    const elements = new Map<string, unknown>();
    for (const entry of elementNodes(nodes)) elements.set(entry.element.id, entry.element);
    const walk = (candidates: LayoutNode[]): { holder: LayoutNode[]; index: number } | null => {
      for (const [index, node] of candidates.entries()) {
        for (const value of Object.values(node)) {
          if (typeof value === "object" && value !== null && (value as ElementNode).id === id) {
            return { holder: candidates, index };
          }
        }
        for (const value of Object.values(node)) {
          if (Array.isArray(value)) {
            const found = walk(value as LayoutNode[]);
            if (found !== null) return found;
          }
        }
      }
      return null;
    };
    return walk(nodes);
  };
  const nodeAt = (holder: LayoutNode[], index: number): LayoutNode => holder[index] as LayoutNode;
  for (const op of ops) {
    const kind = op.op;
    const ref = op.ref as string;
    if (kind === "hide") {
      const entry = elementNodes(next).find((candidate) => candidate.element.id === ref);
      if (entry !== undefined) entry.element.hidden = true;
    } else if (kind === "set_props") {
      const entry = elementNodes(next).find((candidate) => candidate.element.id === ref);
      if (entry !== undefined) Object.assign(entry.element, op.props);
    } else if (kind === "move") {
      const target = op.target as string;
      const position = op.position as number | string;
      const from = findElement(next, ref);
      const anchor = findElement(next, target);
      if (from === null || anchor === null) continue;
      const node = nodeAt(from.holder, from.index);
      if (position === "before" || position === "after") {
        from.holder.splice(from.index, 1);
        const fresh = findElement(next, target);
        if (fresh === null) continue;
        fresh.holder.splice(position === "before" ? fresh.index : fresh.index + 1, 0, node);
      } else if (typeof position === "number") {
        const targetNode = nodeAt(anchor.holder, anchor.index);
        const children = targetNode.children as LayoutNode[] | undefined;
        if (children === undefined) continue;
        from.holder.splice(from.index, 1);
        children.splice(Math.min(position, children.length), 0, node);
      }
    }
  }
  return next;
}

/**
 * Stateful hermetic backend for the #41 flow. Auth, metadata, and the
 * resource API are mocked (the real API shape is covered by pytest); the
 * customization endpoints and the compiled metadata/views move together the
 * way the real compiler does: saving a patch changes the meta ETag and the
 * form layout picks the patch up at once.
 */
async function installBackend(page: Page, state: FakeState): Promise<void> {
  // No Supabase stack in CI: stub the realtime channel so the client never
  // attempts a real connection (see icon-shell.spec.ts).
  await page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    void ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );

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
  // NOTE: `page.route` glob matching proved unreliable for `meta/**`
  // sub-paths with trailing `**` or `?query` in this repo's Playwright
  // version (specific patterns silently lost to the catch-all), so — like
  // the #13 spec — everything below hangs off one `meta/**` catch-all
  // branched on `url.pathname`.
  const navigationBody = {
    navigation: [
      { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
    ],
  };

  const items = (): Record<string, unknown>[] => {
    const list: Record<string, unknown>[] = [];
    if (state.patchOps !== null) {
      list.push({
        id: "patch-1",
        kind: "view_patch",
        target: `${ENTITY}.form`,
        payload: { operations: state.patchOps },
        orphaned: false,
        orphan_reason: null,
      });
    }
    for (const [field, payload] of Object.entries(state.overrides)) {
      list.push({
        id: `override-${field}`,
        kind: "property_override",
        target: field,
        payload,
        orphaned: false,
        orphan_reason: null,
      });
    }
    return list;
  };

  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();
    const viewPatch = (status: number): Promise<void> =>
      json(route, status, {
        id: "patch-1",
        view: "form",
        target: `${ENTITY}.form`,
        operations: state.patchOps,
        orphaned: false,
      });
    if (path === "/api/v1/meta/navigation") return json(route, 200, navigationBody);
    if (path === "/api/v1/meta/test.Customer/orphans") return json(route, 200, []);
    if (path === "/api/v1/meta/test.Customer/customizations/preview") {
      const body = route.request().postDataJSON() as {
        kind: string;
        operations?: Record<string, unknown>[];
      };
      if (body.kind !== "view_patch") return json(route, 400, { title: "unsupported" });
      const layout = applyOps(clone(customerFormView.layout), body.operations ?? []);
      return json(route, 200, {
        kind: "view_patch",
        view: "form",
        target: `${ENTITY}.form`,
        view_type: "form",
        layout,
      });
    }
    if (path === "/api/v1/meta/test.Customer/customizations") {
      return json(route, 200, items());
    }
    if (path === "/api/v1/meta/test.Customer/view-patches" && method === "POST") {
      if (state.patchOps !== null) {
        return json(route, 400, {
          errors: [{ field: "view", message: "A patch already exists" }],
        });
      }
      const body = route.request().postDataJSON() as { operations: Record<string, unknown>[] };
      state.patchOps = body.operations;
      return viewPatch(201);
    }
    if (path === "/api/v1/meta/test.Customer/view-patches/form") {
      if (method === "PATCH") {
        const body = route.request().postDataJSON() as { operations: Record<string, unknown>[] };
        state.patchOps = body.operations;
        return viewPatch(200);
      }
      if (method === "DELETE") {
        state.patchOps = null;
        return route.fulfill({ status: 204, body: "" });
      }
    }
    if (path === "/api/v1/meta/test.Customer/property-overrides" && method === "POST") {
      const body = route.request().postDataJSON() as {
        field: string;
        property: string;
        value: unknown;
      };
      const current = state.overrides[body.field] ?? {};
      state.overrides[body.field] = { ...current, [body.property]: body.value };
      return json(route, 201, {
        field: body.field,
        property: body.property,
        value: body.value,
        target: body.field,
      });
    }
    {
      const overrideMatch = /property-overrides\/(.+?)\/(.+)$/.exec(path);
      if (overrideMatch !== null && method === "DELETE") {
        const current = state.overrides[overrideMatch[1] ?? ""] ?? {};
        // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
        delete current[overrideMatch[2] ?? ""];
        // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- removes a key from a local copy of a string-keyed record
        if (Object.keys(current).length === 0) delete state.overrides[overrideMatch[1] ?? ""];
        return route.fulfill({ status: 204, body: "" });
      }
    }
    const match = /\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/.exec(path);
    const viewType = match?.[2] ?? null;
    const fields = customerMeta.fields.map((field) => ({
      ...field,
      ...(state.overrides[field.name] ?? {}),
    }));
    const dirty = state.patchOps !== null || Object.keys(state.overrides).length > 0;
    if (viewType === null) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        headers: { ETag: dirty ? '"2:patch"' : '"1:abc"' },
        body: JSON.stringify({ ...customerMeta, fields }),
      });
    }
    if (viewType === "form") {
      const layout = applyOps(clone(customerFormView.layout), state.patchOps ?? []);
      return json(route, 200, { ...customerFormView, layout });
    }
    return json(route, 200, customerListView);
  });

  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const match = /\/api\/v1\/resource\/(.+?)(?:\/([^/]+))?$/.exec(url.pathname);
    const id = match?.[2] ?? null;
    if (route.request().method() === "GET" && id === null) {
      return json(route, 200, { items: state.records, next_cursor: null });
    }
    if (route.request().method() === "GET" && id !== null) {
      const found = state.records.find((record) => record.id === id);
      if (found === undefined) return json(route, 404, { title: "not found" });
      return json(route, 200, found);
    }
    return route.fulfill({ status: 405, body: "" });
  });
  // The Activity panel mounts on every record form; feed it the
  // documented empty shapes (later registrations win over the catch-all).
  await stubEmptyActivity(page);
}

function freshState(): FakeState {
  return {
    tenantId: "tenant-1",
    roles: ["Tenant Admin"],
    patchOps: null,
    overrides: {},
    records: customerRecords.map((record) => ({ ...record })),
  };
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login?next=%2Fapp%2Ftest.Customer");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
}

async function openLayoutTab(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Customize" }).click();
  const dialog = page.getByRole("dialog", { name: "Customize Customer" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("tab", { name: "Layout" }).click();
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

test.describe("form layout editor end to end (#41)", () => {
  async function runLayoutFlow(page: Page, width: number, scheme: "light" | "dark"): Promise<void> {
    await page.setViewportSize({ width, height: 800 });
    await page.emulateMedia({ colorScheme: scheme });
    const state = freshState();
    await installBackend(page, state);
    const errors = watchConsoleErrors(page);
    await signIn(page);
    await openLayoutTab(page);
    const dialog = page.getByRole("dialog", { name: "Customize Customer" });

    // Reorder with the keyboard: focus the first field and move it down.
    const firstRow = dialog.getByLabel("Field Customer name");
    await firstRow.focus();
    await expect(firstRow).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(dialog.getByText("Customer name moved down.")).toBeVisible();

    // Hide Email; the preview marks it hidden.
    await dialog.getByRole("button", { name: "Hide Email", exact: true }).click();
    const preview = dialog.getByLabel("Layout preview");
    await expect(preview.getByText("Email")).toBeVisible();
    await expect(preview.getByText("Hidden")).toBeVisible();

    // Rename Phone to Phone number.
    await dialog.getByRole("button", { name: "Rename Phone", exact: true }).click();
    await dialog.getByLabel("Label for phone").fill("Phone number");
    await dialog.getByRole("button", { name: "Apply", exact: true }).click();
    await expect(dialog.getByText("Field renamed to Phone number.")).toBeVisible();

    // Move Phone number to the Notes section.
    await dialog.getByLabel("Move Phone number to section").selectOption("sec_notes");
    await expect(dialog.getByText("Phone number moved to Notes.")).toBeVisible();

    // Save writes one view_patch…
    await dialog.getByRole("button", { name: "Save layout" }).click();
    await expect(page.getByText(/Layout for .* saved/)).toBeVisible();
    expect(state.patchOps).not.toBeNull();
    expect(state.patchOps?.length ?? 0).toBeGreaterThan(0);

    // …and the saved layout survives a reload: the form shows the rename
    // and no longer shows the hidden field.
    await page.keyboard.press("Escape");
    await page.reload();
    await page.getByRole("button", { name: "New", exact: true }).click();
    await expect(page.getByLabel("Phone number")).toBeVisible();
    await expect(page.getByLabel("Email", { exact: true })).toHaveCount(0);
    await page.keyboard.press("Escape");

    // Reset restores the module default.
    await openLayoutTab(page);
    const reopened = page.getByRole("dialog", { name: "Customize Customer" });
    await reopened.getByRole("button", { name: "Reset to default" }).click();
    expect(state.patchOps).toBeNull();
    await page.keyboard.press("Escape");
    await page.reload();
    // The reload preserves the /new URL, so return to the list first.
    await page.goto("/app/test.Customer");
    await page.getByRole("button", { name: "New", exact: true }).click();
    await expect(page.getByLabel("Phone", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Email", { exact: true })).toBeVisible();

    expect(errors).toEqual([]);
  }

  test("reorder, hide, rename, save, and reset on desktop (light)", async ({ page }) => {
    await runLayoutFlow(page, 1280, "light");
  });

  test("reorder, hide, rename, save, and reset on desktop (dark)", async ({ page }) => {
    await runLayoutFlow(page, 1280, "dark");
  });

  async function runOverridesFlow(page: Page, scheme: "light" | "dark"): Promise<void> {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.emulateMedia({ colorScheme: scheme });
    const state = freshState();
    await installBackend(page, state);
    const errors = watchConsoleErrors(page);
    await signIn(page);

    await page.getByRole("button", { name: "Customize" }).click();
    const dialog = page.getByRole("dialog", { name: "Customize Customer" });
    await dialog.getByRole("tab", { name: "Overrides" }).click();

    // Tightening the rules: optional fields can become required…
    await dialog.getByRole("checkbox", { name: "required for Email" }).check();
    await expect(dialog.getByText("Overridden").first()).toBeVisible();
    expect(state.overrides.email).toMatchObject({ required: true });

    // …but module-required fields render locked with the reason (`.first()`:
    // the string matches both the <p> and its wrapping row).
    await expect(
      dialog.getByText("Already required by the module — a tenant cannot loosen it.").first(),
    ).toBeVisible();

    // Orphans: nothing is orphaned in this build.
    await expect(dialog.getByText("No orphaned customizations.").first()).toBeVisible();

    expect(errors).toEqual([]);
  }

  test("field overrides tighten and locked rules explain on desktop (light)", async ({ page }) => {
    await runOverridesFlow(page, "light");
  });

  test("field overrides tighten and locked rules explain on desktop (dark)", async ({ page }) => {
    await runOverridesFlow(page, "dark");
  });

  async function runMobileNotice(page: Page, scheme: "light" | "dark"): Promise<void> {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.emulateMedia({ colorScheme: scheme });
    await installBackend(page, freshState());
    const errors = watchConsoleErrors(page);
    await signIn(page);
    await openLayoutTab(page);
    const dialog = page.getByRole("dialog", { name: "Customize Customer" });

    // Desktop-first editor: a clear message plus the read-only field list,
    // and the page never traps — Escape closes the dialog.
    await expect(dialog.getByText("needs a wider screen")).toBeVisible();
    await expect(dialog.getByLabel("Fields in this form").getByText("Customer name")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    expect(errors).toEqual([]);
  }

  test("layout editor degrades to a read-only list at 375px (light)", async ({ page }) => {
    await runMobileNotice(page, "light");
  });

  test("layout editor degrades to a read-only list at 375px (dark)", async ({ page }) => {
    await runMobileNotice(page, "dark");
  });
});
