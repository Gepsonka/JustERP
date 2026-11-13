import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { stubEmptyActivity } from "./activity-stubs.js";

const ENTITY = "test.Node";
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

const NODE_META = {
  key: ENTITY,
  module: "test",
  table: "test.node",
  label: "Node",
  title_field: "title",
  search_fields: ["title"],
  metadata_version: 1,
  fields: [
    {
      name: "title",
      type: "data",
      label: "Title",
      in_list_view: true,
      in_filter: true,
    },
    { name: "parent", type: "link", label: "Parent", target: ENTITY },
  ],
  tree: { parent: "parent", max_depth: 32 },
  views: {},
};

const NODE_LIST_VIEW = {
  key: `${ENTITY}.list`,
  view_type: "list",
  layout: [
    {
      table: { id: "tbl_nodes" },
      children: [{ column: { id: "c_title", field: "title" } }],
    },
  ],
};

const RECORDS: Record<string, unknown>[] = [
  { id: "n-root", name: "N-ROOT", title: "root", parent: null },
  { id: "n-a", name: "N-A", title: "alpha", parent: "n-root" },
  { id: "n-g", name: "N-G", title: "gamma", parent: "n-a" },
];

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

interface Leaf {
  field?: string;
  op?: string;
  value?: unknown;
  include_self?: boolean;
  and?: Leaf[];
}

/** Anchor by id or name, then walk parent links (mirrors the API walk). */
function subtreeIds(condition: Leaf): Set<unknown> {
  const matched = new Set<unknown>();
  const anchor =
    RECORDS.find((record) => record["id"] === condition.value) ??
    RECORDS.find((record) => record["name"] === condition.value);
  if (anchor === undefined || condition.op !== "descendant_of") return matched;
  if (condition.include_self === true) matched.add(anchor["id"]);
  let frontier: unknown[] = [anchor["id"]];
  const seen = new Set<unknown>(frontier);
  while (frontier.length > 0) {
    const next: unknown[] = [];
    for (const record of RECORDS) {
      if (frontier.includes(record["parent"]) && !seen.has(record["id"])) {
        seen.add(record["id"]);
        matched.add(record["id"]);
        next.push(record["id"]);
      }
    }
    frontier = next;
  }
  return matched;
}

function matches(record: Record<string, unknown>, condition: Leaf): boolean {
  if (condition.and !== undefined) {
    return condition.and.every((child) => matches(record, child));
  }
  if (condition.field === undefined) return true;
  if (condition.op === "descendant_of") {
    return subtreeIds(condition).has(record["id"]);
  }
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
}

/** Fully mocked backend: Supabase Auth plus a tree entity's metadata and rows. */
async function installBackend(page: Page): Promise<void> {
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
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    const match = url.pathname.match(/\/api\/v1\/meta\/(.+?)(?:\/views\/(.+))?$/);
    const viewType = match?.[2] ?? null;
    if (viewType === null) {
      return json(route, 200, NODE_META, { ETag: '"1:abc"' });
    }
    if (viewType !== "list") return json(route, 404, { title: "not found" });
    return json(route, 200, NODE_LIST_VIEW, { ETag: '"1:abc"' });
  });
  await page.route("**/api/v1/resource/**", async (route) => {
    if (route.request().method() !== "GET") {
      return route.fulfill({ status: 405, body: "" });
    }
    const url = new URL(route.request().url());
    const raw = url.searchParams.get("filters");
    let items = [...RECORDS];
    if (raw !== null && raw !== "") {
      const condition = JSON.parse(raw) as Leaf;
      items = items.filter((record) => matches(record, condition));
    }
    return json(route, 200, { items, next_cursor: null });
  });
  await stubEmptyActivity(page);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
}

test.describe("tree list filters (issue #263)", () => {
  test("descendant_of narrows the list to the subtree", async ({ page }) => {
    await installBackend(page);
    await signIn(page);
    await page.goto(`/app/${ENTITY}`);
    await expect(page.getByRole("heading", { name: "Node" })).toBeVisible();
    await expect(page.getByRole("table")).toContainText("root");

    await page.getByLabel("Descendant of").fill("N-A");
    await expect(page.getByRole("table")).not.toContainText("root");
    await expect(page.getByRole("table")).toContainText("gamma");
  });
});
