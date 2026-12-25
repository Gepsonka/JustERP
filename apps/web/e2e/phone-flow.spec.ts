/**
 * One full flow on a phone (issue #108): sign in, find a document in a
 * filtered card list, edit a child row, save, approve. Runs with a touch
 * screen, in light and dark, with an accessibility check on every screen.
 */
import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";
import {
  ITEM,
  itemMeta,
  itemRecords,
  ORDER,
  orderFormView,
  orderMeta,
  orderRecords,
} from "../src/test/orderFixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import { stubShellBoot, stubThemeMode } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

const WORKFLOW = {
  workflow: "Order Approval",
  entity: ORDER,
  state_field: "workflow_state",
  initial_state: "Draft",
  states: [
    { name: "Draft", docstatus: 0, edit_roles: ["Sales User"] },
    { name: "Approved", docstatus: 1, style: "success" },
  ],
  transitions: [
    {
      name: "Approve",
      from: "Draft",
      to: "Approved",
      roles: ["Sales User"],
      require_comment: true,
    },
  ],
};

type Doc = Record<string, unknown>;

interface Backend {
  orders: Doc[];
  /** Filters of every list request, newest last. */
  filters: string[];
  comments: unknown[];
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

/** The server's job on save: one amount per row and the sum over them. */
function withTotals(order: Doc): Doc {
  const lines = (order.lines as Doc[]).map((line) => ({
    ...line,
    amount: `${String(line.qty)}.00`,
  }));
  const total = lines.reduce((sum, line) => sum + Number(line.amount), 0);
  return { ...order, lines, grand_total: total.toFixed(2) };
}

async function installBackend(page: Page, scheme: "light" | "dark"): Promise<Backend> {
  const backend: Backend = {
    orders: orderRecords.map((order) => ({ ...order, workflow_state: "Draft" })),
    filters: [],
    comments: [],
  };
  await stubAuth(page);
  await page.route("**/api/v1/me", (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Sales User"] }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/meta/navigation")) {
      return json(route, 200, {
        navigation: [{ section: "Sales", label: "Orders", path: `/app/${ORDER}` }],
      });
    }
    if (path.endsWith(`/${ORDER}/views/form`)) return json(route, 200, orderFormView);
    if (path.includes("/views/")) return json(route, 404, { title: "not found" });
    if (path.endsWith(`/${ITEM}`)) return json(route, 200, itemMeta);
    return json(route, 200, { ...orderMeta, workflow: WORKFLOW });
  });
  await page.route(`**/api/v1/resource/${ITEM}**`, (route) =>
    json(route, 200, { items: itemRecords, next_cursor: null }),
  );
  await page.route(`**/api/v1/resource/${ITEM}/*`, (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1);
    if (id === "search") return json(route, 200, { items: itemRecords });
    return json(route, 200, itemRecords.find((item) => item.id === id) ?? {});
  });
  await page.route(`**/api/v1/resource/${ORDER}**`, (route) => {
    const filters = new URL(route.request().url()).searchParams.get("filters") ?? "";
    backend.filters.push(filters);
    const items = backend.orders.filter(
      (order) => !filters.includes("Draft") || order.status === "Draft",
    );
    return json(route, 200, { items, next_cursor: null });
  });
  await page.route(`**/api/v1/resource/${ORDER}/**`, (route) => {
    const request = route.request();
    const [id, , action] = new URL(request.url()).pathname.split("/").slice(5);
    const index = backend.orders.findIndex((order) => order.id === id);
    const order = backend.orders[index];
    if (order === undefined) return json(route, 404, { title: "not found" });
    if (request.method() === "GET") return json(route, 200, order);
    const body = request.postDataJSON() as Doc;
    const version = Number(order.version) + 1;
    const next =
      action === "Approve"
        ? { ...order, workflow_state: "Approved", version }
        : withTotals({ ...order, ...body, version });
    if (action === "Approve") backend.comments.push(body.comment);
    backend.orders[index] = next;
    return json(route, 200, next);
  });
  await stubEmptyActivity(page);
  await stubShellBoot(page);
  await stubThemeMode(page, scheme);
  return backend;
}

async function expectAccessible(page: Page): Promise<void> {
  // Axe measures colours: wait out the sheets' and dialogs' fade-in.
  await page.evaluate(() =>
    Promise.all(document.getAnimations().map((animation) => animation.finished)),
  );
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(
    violations.map((violation) => ({
      rule: violation.id,
      nodes: violation.nodes.map((node) => node.target),
    })),
  ).toEqual([]);
}

async function expectNoSideScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBe(0);
}

/** Every visible control offers a 44px target, counting enlarged hit areas (`::after`). */
async function expectTouchTargets(page: Page): Promise<void> {
  const small = await page.evaluate(() => {
    const controls = document.querySelectorAll<HTMLElement>("button, input, [role=combobox]");
    return [...controls].flatMap((control) => {
      const box = control.getBoundingClientRect();
      if (box.width <= 1 || box.height <= 1 || control.closest("[aria-hidden=true]")) return [];
      const after = getComputedStyle(control, "::after");
      const grown = after.content !== "none" && after.position === "absolute";
      const height = grown ? parseFloat(after.height) : box.height;
      const width = grown ? parseFloat(after.width) : box.width;
      return height < 43.5 || width < 43.5
        ? [`${control.getAttribute("aria-label") ?? control.textContent}: ${width}x${height}`]
        : [];
    });
  });
  expect(small).toEqual([]);
}

test.use({ viewport: { width: 375, height: 667 }, hasTouch: true, isMobile: true });

for (const scheme of ["light", "dark"] as const) {
  test(`find, edit, save and approve an order on a phone (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    const backend = await installBackend(page, scheme);

    await page.goto(`/login?next=${encodeURIComponent(`/app/${ORDER}`)}`);
    await expectNoSideScroll(page);
    await page.getByLabel(/email/i).fill("test@example.com");
    await page.getByLabel(/password/i).fill("secret");
    await page.getByRole("button", { name: "Sign in" }).tap();

    // List: cards, folded filters.
    await expect(page.getByRole("link", { name: /ORD-0002/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /ORD-0001/ })).toContainText("Bolt M8");
    await expectNoSideScroll(page);
    await expectTouchTargets(page);
    await expectAccessible(page);
    await page.getByRole("button", { name: "Filters" }).tap();
    await page.getByRole("combobox", { name: "Status" }).tap();
    await page.getByRole("option", { name: "Draft" }).tap();
    await expect.poll(() => backend.filters.at(-1)).toContain("Draft");
    await expect(page.getByRole("link", { name: /ORD-0001/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /ORD-0002/ })).toBeHidden();

    // Form: Save is in reach without scrolling, whatever the scroll position.
    await page.getByRole("link", { name: /ORD-0001/ }).tap();
    const actions = page.getByRole("group", { name: "Form actions" });
    const save = actions.getByRole("button", { name: "Save" });
    await expect(save).toBeInViewport({ ratio: 1 });
    await expect(actions).toContainText("$1,026.90");
    await expectNoSideScroll(page);
    await expectTouchTargets(page);
    await expectAccessible(page);

    // Child row: search the linked item and change the quantity in the sheet.
    await page.getByRole("button", { name: /Edit row 1/ }).tap();
    const sheet = page.getByRole("dialog", { name: "Lines: row 1 of 2" });
    await expectAccessible(page);
    await sheet.getByRole("combobox", { name: /Item/ }).tap();
    const picker = page.getByRole("dialog", { name: "Item" });
    await picker.getByPlaceholder("Search…").fill("nut");
    await picker.getByRole("option", { name: /Nut M8/ }).tap();
    await expect(sheet.getByRole("combobox", { name: /Item/ })).toContainText("Nut M8");
    await sheet.getByRole("textbox", { name: /Quantity/ }).fill("6");
    await sheet.getByRole("button", { name: "Done" }).tap();
    await expect(page.getByRole("button", { name: /Edit row 1/ })).toContainText("Quantity 6");
    await expect(page.getByText("Totals update when you save.")).toBeVisible();

    await save.tap();
    await expect(actions).toContainText("$16.00");
    await expect(page.getByText("Totals update when you save.")).toBeHidden();
    expect(backend.orders[0]?.lines).toMatchObject([
      { id: "line-1", item: "item-nut", qty: "6" },
      { id: "line-2" },
    ]);

    // Workflow action with a comment, from the same bar.
    await actions.getByRole("button", { name: "Approve" }).tap();
    const dialog = page.getByRole("dialog", { name: "Approve" });
    await expectAccessible(page);
    await dialog.getByLabel("Comment").fill("Fine by me");
    await dialog.getByRole("button", { name: "Confirm" }).tap();
    await expect(page.getByTitle("Status: Approved")).toBeVisible();
    expect(backend.comments).toEqual(["Fine by me"]);
  });
}

test("the action bar leaves the last field and the drawer its last entry reachable", async ({
  page,
}) => {
  await installBackend(page, "light");
  await page.goto(`/login?next=${encodeURIComponent(`/app/${ORDER}/order-1`)}`);
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).tap();

  // Scrolled to the end, the bar sits below the content instead of on it.
  const bar = page.getByRole("group", { name: "Form actions" });
  await expect(bar).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  const comment = page.getByRole("complementary", { name: "Activity" });
  const [barBox, lastBox] = [await bar.boundingBox(), await comment.boundingBox()];
  expect(lastBox!.y + lastBox!.height).toBeLessThanOrEqual(barBox!.y);

  // Jumping to a field (keyboard, "next" on the phone's keyboard) stops
  // clear of the bars at both ends.
  const total = page.getByRole("textbox", { name: "Grand total" });
  await page.evaluate(() => window.scrollTo(0, 0));
  await total.evaluate((field) => field.scrollIntoView({ block: "nearest" }));
  const totalBox = await total.boundingBox();
  expect(totalBox!.y + totalBox!.height).toBeLessThanOrEqual((await bar.boundingBox())!.y);
  const reference = page.getByRole("textbox", { name: "Reference" });
  await reference.evaluate((field) => field.scrollIntoView({ block: "nearest" }));
  const headerBox = await page.getByRole("banner").boundingBox();
  expect((await reference.boundingBox())!.y).toBeGreaterThanOrEqual(
    headerBox!.y + headerBox!.height,
  );

  // The drawer scrolls, so signing out works on short screens too.
  await page.setViewportSize({ width: 375, height: 480 });
  await page.getByRole("button", { name: "Open header menu" }).tap();
  await page.getByRole("dialog").getByRole("button", { name: "Sign out" }).tap();
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
});
