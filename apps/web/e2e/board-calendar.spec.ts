import { type Page, type Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import {
  customerFormView,
  customerKanbanView,
  customerListView,
  customerMeta,
  customerRecords,
  taskCalendarView,
  taskMeta,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubShellBoot, stubThemeMode } from "./fixtures.js";

const CUSTOMER = "test.Customer";
const TASK = "test.Task";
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
  records: Record<string, unknown>[];
}

function dayKey(offsetDays: number): string {
  const date = new Date();
  date.setDate(date.getDate() + offsetDays);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

function taskSeeds(): Record<string, unknown>[] {
  return [
    {
      id: "task-1",
      name: "TASK-00001",
      title: "Write report",
      due_date: dayKey(0),
      priority: "High",
      version: 1,
    },
    {
      id: "task-2",
      name: "TASK-00002",
      title: "Review draft",
      due_date: dayKey(2),
      priority: "Low",
      version: 1,
    },
  ];
}

const TASK_FORM_VIEW = {
  key: `${TASK}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main", columns: 2 },
      children: [
        { field: { id: "f_title", field: "title" } },
        { field: { id: "f_due", field: "due_date" } },
      ],
    },
  ],
};

function json(
  route: Route,
  status: number,
  body: unknown,
  headers?: Record<string, string>,
): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers,
    body: JSON.stringify(body),
  });
}

function matchesCondition(
  record: Record<string, unknown>,
  condition: { field?: string; op?: string; value?: unknown; and?: unknown[] },
): boolean {
  if (Array.isArray(condition.and)) {
    return condition.and.every((child) => matchesCondition(record, child as typeof condition));
  }
  if (condition.field === undefined) return true;
  const actual = record[condition.field];
  switch (condition.op) {
    case "=":
      return actual === condition.value;
    case "is_null":
      return actual === null || actual === undefined || actual === "";
    case ">=":
      if (typeof actual === "number" && typeof condition.value === "number") {
        return actual >= condition.value;
      }
      if (typeof actual === "string" && typeof condition.value === "string") {
        return actual >= condition.value;
      }
      return false;
    case "<":
      if (typeof actual === "number" && typeof condition.value === "number") {
        return actual < condition.value;
      }
      if (typeof actual === "string" && typeof condition.value === "string") {
        return actual < condition.value;
      }
      return false;
    case "like":
      if (typeof actual !== "string" || typeof condition.value !== "string") return false;
      return new RegExp(`^${(condition.value as string).replace(/%/g, ".*")}$`, "i").test(actual);
    default:
      return true;
  }
}

/** Hermetic backend for both entities: Supabase Auth + metadata + resource API. */
export async function installBackend(
  page: Page,
  state: { customer: FakeState; task: FakeState },
): Promise<void> {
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

  const views: Record<string, Record<string, unknown>> = {
    [CUSTOMER]: {
      form: customerFormView as unknown as Record<string, unknown>,
      list: customerListView as unknown as Record<string, unknown>,
      kanban: customerKanbanView as unknown as Record<string, unknown>,
    },
    [TASK]: {
      form: TASK_FORM_VIEW,
      calendar: taskCalendarView as unknown as Record<string, unknown>,
    },
  };

  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/);
    const entity = decodeURIComponent(match?.[1] ?? "");
    const viewType = match?.[2] ?? null;
    if (viewType === null) {
      const meta = entity === TASK ? taskMeta : customerMeta;
      return json(route, 200, meta, { ETag: '"1:abc"' });
    }
    const view = views[entity]?.[viewType];
    if (view === undefined) return json(route, 404, { title: "not found" });
    return json(route, 200, view, { ETag: '"1:abc"' });
  });

  await page.route("**/api/v1/resource/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/v1\/resource\/(.+?)(?:\/([^/]+))?$/);
    const entity = decodeURIComponent(match?.[1] ?? "");
    const id = match?.[2] !== undefined ? decodeURIComponent(match[2]) : null;
    const bucket = entity === TASK ? state.task : state.customer;
    const method = route.request().method();

    if (method === "GET" && id === null) {
      const filters = url.searchParams.get("filters");
      const limit = Number(url.searchParams.get("limit") ?? "20");
      const cursor = url.searchParams.get("cursor");
      let items = [...bucket.records];
      if (filters !== null && filters !== "") {
        const condition = JSON.parse(filters) as Parameters<typeof matchesCondition>[1];
        items = items.filter((record) => matchesCondition(record, condition));
      }
      const offset = cursor === null ? 0 : Number(cursor);
      const page = items.slice(offset, offset + limit);
      const next = offset + limit < items.length ? String(offset + limit) : null;
      return json(route, 200, { items: page, next_cursor: next });
    }
    if ((method === "PATCH" || method === "PUT") && id !== null) {
      const index = bucket.records.findIndex((record) => record["id"] === id);
      if (index === -1) return json(route, 404, { title: "not found" });
      const body = route.request().postDataJSON() as Record<string, unknown>;
      const current = bucket.records[index] as Record<string, unknown>;
      if (body["version"] !== current["version"]) {
        return json(route, 409, {
          title: "modified concurrently",
          details: { current_version: current["version"] },
        });
      }
      const next = { ...current, ...body, version: (current["version"] as number) + 1 };
      bucket.records[index] = next;
      return json(route, 200, next);
    }
    return route.fulfill({ status: 405, body: "" });
  });
  // The Activity panel mounts on every record form; feed it the
  // documented empty shapes (later registrations win over the catch-all).
  await stubEmptyActivity(page);
  // Renderer-gated controls (§9.12): verdicts on, so the Kanban and
  // Calendar switcher buttons render for entities that offer them.
  // Registered after the meta catch-all, which would otherwise answer
  // `/features` with a metadata shape the parser rejects.
  // Plus the share probe behind the form's More menu (issue #306).
  await stubShellBoot(page);
  await stubThemeMode(page);
}

export function freshState(): { customer: FakeState; task: FakeState } {
  return {
    customer: { records: customerRecords.map((record) => ({ ...record })) },
    task: { records: taskSeeds() },
  };
}

export async function signIn(page: Page): Promise<void> {
  // Land on the stubbed list (issue #306): the default landing has no
  // hermetic backend here and would fall through to a real server.
  await page.goto("/login?next=%2Fapp%2Ftest.Customer");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  // Wait for the sign-in to finish: a navigation right after the click would abort the
  // request, the session would never be stored and the app would bounce back to /login.
  await page.waitForURL(/\/app\//);
}

const VIEWPORTS = [1280, 375] as const;
const SCHEMES = ["light", "dark"] as const;

for (const width of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`board and calendar at ${width}px in ${scheme}`, () => {
      test.use({ viewport: { width, height: 812 }, colorScheme: scheme });

      test("switches to Kanban and moves a card with the keyboard", async ({ page }) => {
        await installBackend(page, freshState());
        await signIn(page);
        await page.goto(`/app/${CUSTOMER}`);

        await page.getByRole("button", { name: "Kanban", exact: true }).click();
        const lead = page.getByRole("region", { name: /Lead/ });
        await expect(lead.getByText("Globex", { exact: true })).toBeVisible();

        await page.getByRole("button", { name: "Move Globex to another column" }).click();
        await page.getByRole("menuitem", { name: "Move to Active" }).click();

        const active = page.getByRole("region", { name: /Active/ });
        await expect(active.getByText("Globex", { exact: true })).toBeVisible();
      });

      test("moves a card with drag and drop", async ({ page }) => {
        await installBackend(page, freshState());
        await signIn(page);
        await page.goto(`/app/${CUSTOMER}?view=kanban`);

        await expect(
          page.getByRole("region", { name: /Lead/ }).getByText("Globex", { exact: true }),
        ).toBeVisible();
        await page
          .getByTestId("kanban-card-rec-2")
          .dragTo(page.getByRole("region", { name: /Active/ }));

        await expect(
          page.getByRole("region", { name: /Active/ }).getByText("Globex", { exact: true }),
        ).toBeVisible();
      });

      test("calendar shows events, opens one, and creates from a day", async ({ page }) => {
        await installBackend(page, freshState());
        await signIn(page);
        await page.goto(`/app/${TASK}`);

        // The list is the default view; the switcher offers the calendar.
        await page.getByRole("button", { name: "Calendar", exact: true }).click();

        // The agenda replaces the grid under 768px, so scope every event
        // query to the container the viewport actually shows.
        const scope =
          width >= 768
            ? page.getByRole("grid", { name: "Month view" })
            : page.getByRole("list", { name: "Agenda" });

        // Month view lists the seeded events (agenda on narrow screens).
        await expect(scope.getByText("Write report", { exact: true })).toBeVisible();
        await expect(scope.getByText("Review draft", { exact: true })).toBeVisible();

        // Opening an event lands on its form.
        await scope.getByRole("link", { name: "Write report" }).click();
        await expect(page).toHaveURL(new RegExp(`/app/${TASK}/task-1`));

        // Clicking an empty day creates a document prefilled with that date.
        // The agenda only lists days that have events, so narrow screens
        // create from the week view, which renders every day.
        await page.goto(`/app/${TASK}?view=calendar`);
        if (width >= 768) {
          const emptyDay = dayKey(1);
          await page
            .getByRole("grid", { name: "Month view" })
            .getByTestId(`create-event-${emptyDay}`)
            .click();
          await expect(page).toHaveURL(new RegExp(`due_date=${emptyDay}`));
        } else {
          const today = dayKey(0);
          await page.getByRole("button", { name: "Week", exact: true }).click();
          await page.getByTestId(`create-event-${today}`).click();
          await expect(page).toHaveURL(new RegExp(`due_date=${today}`));
        }
      });
    });
  }
}
