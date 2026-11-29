import type { Page, Route } from "@playwright/test";
import { customerFormView, customerListView, customerMeta } from "../src/test/fixtures.js";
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

const ENTITY = "test.Customer";
const DOC = "11111111-1111-1111-1111-111111111111";

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

const CREATED_AT = "2026-10-31T11:58:00.000Z";

interface FakeComment {
  id: string;
  body: string;
  mentions: string[];
  edited: boolean;
  deleted: boolean;
}

function installBackend(page: Page): { posted: { body: string; mentions: string[] }[] } {
  const comments: FakeComment[] = [];
  const posted: { body: string; mentions: string[] }[] = [];
  let sequence = 1;

  void page.routeWebSocket("**/realtime/v1/websocket**", (ws) => {
    void ws.close();
  });
  void page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  void page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  void page.route("**/auth/v1/logout**", async (route) => route.fulfill({ status: 204, body: "" }));
  // The form probes the share list to decide whether to offer "Share" (#92): answer it
  // like any other route, an unanswered request is logged as a console error.
  void page.route("**/api/v1/shares**", async (route) => json(route, 200, []));
  void page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  void page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  void page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [{ section: "Sales", label: "Customers", path: "/app/test.Customer" }],
      });
    }
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerFormView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    return json(route, 200, customerMeta);
  });

  // Generic fallback first: Playwright gives precedence to the most
  // recently registered matching route, so specific routes below win.
  void page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );

  const doc = () => ({
    id: DOC,
    customer_name: "Acme",
    email: null,
    phone: null,
    status: "Lead",
    notes: null,
    name: "CUST-00001",
    version: 1,
  });

  void page.route(`**/api/v1/resource/${ENTITY}/${DOC}/timeline*`, async (route) =>
    json(route, 200, {
      items: [
        {
          id: "audit-1",
          kind: "created",
          action: "create",
          actor: { id: "user-2", label: "Ada Lovelace" },
          at: CREATED_AT,
        },
        ...comments.map((comment) =>
          comment.deleted
            ? {
                id: `comment:${comment.id}`,
                kind: "comment",
                action: "delete",
                actor: { id: "user-1" },
                at: CREATED_AT,
                deleted: true,
              }
            : {
                id: `comment:${comment.id}`,
                kind: "comment",
                action: "create",
                actor: { id: "user-1" },
                at: CREATED_AT,
                body: comment.body,
                mentions: comment.mentions,
                edited: comment.edited,
                edited_at: comment.edited ? CREATED_AT : null,
              },
        ),
      ],
      next_cursor: null,
    }),
  );
  void page.route(`**/api/v1/resource/${ENTITY}/${DOC}/mentionable**`, async (route) =>
    json(route, 200, {
      items: [
        { id: "user-2", label: "Ada Lovelace" },
        { id: "user-3", label: "Alan Turing" },
        { id: "user-9", label: "demo-admin@justerp.test" },
      ],
    }),
  );
  void page.route(`**/api/v1/resource/${ENTITY}/${DOC}/comments`, async (route) => {
    if (route.request().method() === "POST") {
      const payload = route.request().postDataJSON() as { body: string; mentions: string[] };
      posted.push({ body: payload.body, mentions: payload.mentions });
      const comment: FakeComment = {
        id: `comment-${sequence}`,
        body: payload.body,
        mentions: payload.mentions,
        edited: false,
        deleted: false,
      };
      sequence += 1;
      comments.unshift(comment);
      return json(route, 201, {
        id: comment.id,
        author: { id: "user-1", label: "Test User" },
        at: CREATED_AT,
        edited: false,
        edited_at: null,
        body: comment.body,
        mentions: comment.mentions,
      });
    }
    return json(route, 200, { items: [], next_cursor: null });
  });
  void page.route(`**/api/v1/resource/${ENTITY}/${DOC}/comments/*`, async (route) => {
    const method = route.request().method();
    const commentId = route.request().url().split("/").pop() ?? "";
    const comment = comments.find((entry) => entry.id === commentId);
    if (method === "PATCH" && comment !== undefined) {
      const payload = route.request().postDataJSON() as { body: string };
      comment.body = payload.body;
      comment.edited = true;
      return json(route, 200, {
        id: comment.id,
        author: { id: "user-1" },
        at: CREATED_AT,
        edited: true,
        edited_at: CREATED_AT,
        body: comment.body,
        mentions: comment.mentions,
      });
    }
    if (method === "DELETE" && comment !== undefined) {
      comment.deleted = true;
      return route.fulfill({ status: 204, body: "" });
    }
    return json(route, 404, { title: "not found" });
  });
  void page.route(`**/api/v1/resource/${ENTITY}/${DOC}`, async (route) => json(route, 200, doc()));
  return { posted };
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}

/** The visible activity container (aside on wide screens, section below on narrow). */
async function activityPanel(page: Page) {
  const panels = page.getByTestId("activity-panel");
  if (await panels.first().isVisible()) return panels.first();
  return panels.last();
}

async function runActivityFlow(page: Page, width: number, scheme: "light" | "dark") {
  await page.emulateMedia({ colorScheme: scheme });
  await page.setViewportSize({ width, height: 800 });
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
      errors.push(message.text());
    }
  });
  const backend = installBackend(page);
  await signIn(page);
  await page.goto(`/app/${ENTITY}/${DOC}`);
  await expect(page.getByRole("heading", { name: "Acme" })).toBeVisible();

  const panel = await activityPanel(page);
  await expect(panel.getByText("created this record")).toBeVisible();

  // Add a comment with a mention, fully keyboard-driven: ArrowDown moves
  // the highlight, Enter selects into the composer (no newline). The
  // query targets the e-mail-style label so the spec also proves labels
  // containing `@` insert exactly once.
  // The mention Popover (like all Radix overlays) portals to
  // document.body, so it is queried page-wide, not inside the panel.
  const composer = panel.getByLabel("Write a comment");
  await composer.fill("Hello @dem");
  await expect(page.getByRole("option", { name: "demo-admin@justerp.test" })).toBeVisible();
  await composer.press("ArrowDown");
  await composer.press("Enter");
  await expect(composer).toHaveValue("Hello @demo-admin@justerp.test ");
  await panel.getByRole("button", { name: "Comment" }).click();
  await expect(panel.getByText("commented")).toBeVisible();
  await expect(panel.getByText("@demo-admin@justerp.test", { exact: true })).toBeVisible();
  // The signed-in user's own item reads "You"; the POST carried the id.
  await expect(panel.getByText("You", { exact: true })).toBeVisible();
  expect(backend.posted).toHaveLength(1);
  expect(backend.posted[0]).toEqual({
    body: "Hello @demo-admin@justerp.test",
    mentions: ["user-9"],
  });

  // Edit it.
  await panel.getByRole("button", { name: "Comment actions" }).click();
  await page.getByRole("menuitem", { name: "Edit" }).click();
  await panel.getByLabel("Edit comment").fill("Hello @demo-admin@justerp.test (updated)");
  await panel.getByRole("button", { name: "Save" }).click();
  await expect(panel.getByText("(edited)")).toBeVisible();

  // Delete it behind the confirm dialog.
  await panel.getByRole("button", { name: "Comment actions" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
  await expect(panel.getByText("This comment was deleted.", { exact: true })).toBeVisible();

  expect(errors).toEqual([]);
}

test("activity panel comment lifecycle on desktop (light)", async ({ page }) => {
  await runActivityFlow(page, 1280, "light");
});

test("activity panel comment lifecycle on desktop (dark)", async ({ page }) => {
  await runActivityFlow(page, 1280, "dark");
});

test("activity panel comment lifecycle at 375px (light)", async ({ page }) => {
  await runActivityFlow(page, 375, "light");
});

test("activity panel comment lifecycle at 375px (dark)", async ({ page }) => {
  await runActivityFlow(page, 375, "dark");
});
