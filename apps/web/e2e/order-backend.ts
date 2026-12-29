/** Orders with child rows, totals and a workflow for the phone specs (issue #108). */
import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route } from "@playwright/test";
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
import { stubFrontendModulesEmpty, stubShellBoot, stubThemeMode } from "./fixtures.js";
import { expect } from "./hermetic.js";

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

export interface OrderBackend {
  orders: Doc[];
  /** Set to refuse the next saves. */
  refuse: { status: number; body: unknown } | null;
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

/** In-memory orders with a workflow, for one signed-out browser page. */
export async function installOrders(
  page: Page,
  scheme: "light" | "dark" = "light",
  {
    roles = ["Sales User"],
    signedIn = false,
    transition = "Approve",
  }: { roles?: string[]; signedIn?: boolean; transition?: string } = {},
): Promise<OrderBackend> {
  const backend: OrderBackend = {
    orders: orderRecords.map((order) => ({ ...order, workflow_state: "Draft" })),
    refuse: null,
    filters: [],
    comments: [],
  };
  await stubAuth(page, { signedIn });
  await page.route("**/api/v1/me", (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles }),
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
    if (path.endsWith("/customizations")) return json(route, 200, { customizations: [] });
    if (path.endsWith(`/${ORDER}/views/form`)) return json(route, 200, orderFormView);
    if (path.includes("/views/")) return json(route, 404, { title: "not found" });
    if (path.endsWith(`/${ITEM}`)) return json(route, 200, itemMeta);
    return json(route, 200, {
      ...orderMeta,
      caller_rights: {
        create: true,
        write: true,
        delete: true,
        submit: true,
        cancel: true,
        export: roles.includes("Tenant Admin"),
      },
      workflow: {
        ...WORKFLOW,
        transitions: WORKFLOW.transitions.map((step) => ({ ...step, name: transition })),
      },
    });
  });
  await stubFrontendModulesEmpty(page);
  await page.route(`**/api/v1/resource/${ITEM}**`, (route) =>
    json(route, 200, { items: itemRecords, next_cursor: null }),
  );
  await page.route(`**/api/v1/resource/${ITEM}/*`, (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1);
    if (id === "search") {
      const query = new URL(route.request().url()).searchParams.get("q") ?? "";
      const items = itemRecords.filter((item) =>
        String(item.item_name).toLowerCase().includes(query.toLowerCase()),
      );
      return json(route, 200, { items });
    }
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
    if (backend.refuse !== null) return json(route, backend.refuse.status, backend.refuse.body);
    const body = request.postDataJSON() as Doc;
    const version = Number(order.version) + 1;
    const next =
      action === "Approve"
        ? { ...order, workflow_state: "Approved", docstatus: 1, version }
        : withTotals({ ...order, ...body, version });
    if (action === "Approve") backend.comments.push(body.comment);
    backend.orders[index] = next;
    return json(route, 200, next);
  });
  await page.route("**/api/v1/realtime/stream**", (route) =>
    route.fulfill({ status: 200, contentType: "text/event-stream", body: ": idle\n\n" }),
  );
  await stubEmptyActivity(page);
  await stubShellBoot(page);
  await stubThemeMode(page, scheme);
  return backend;
}

/**
 * No axe violations. Pass a part of the page when a menu hides the rest, or
 * rules that do not fit the screen in question (say why at the call).
 */
export async function expectAccessible(
  page: Page,
  { part, except = [] }: { part?: string; except?: string[] } = {},
): Promise<void> {
  // Axe measures colours: wait out the sheets' and dialogs' fade-in. A cancelled one is over too.
  await page.evaluate(() =>
    Promise.allSettled(document.getAnimations().map((animation) => animation.finished)),
  );
  const axe = new AxeBuilder({ page }).disableRules(except);
  const { violations } = await (part === undefined ? axe : axe.include(part)).analyze();
  expect(
    violations.map((violation) => ({
      rule: violation.id,
      nodes: violation.nodes.map((node) => node.target),
    })),
  ).toEqual([]);
}

export async function boxOf(target: Locator) {
  const box = await target.boundingBox();
  if (box === null) throw new Error("not on the page");
  return box;
}

/** The shell in `language`; the records' own labels stay English. */
export async function speak(page: Page, language: string): Promise<void> {
  const languages = [
    { code: "en", name: "English", english_name: "English", direction: "ltr" },
    { code: "hu", name: "Magyar", english_name: "Hungarian", direction: "ltr" },
  ];
  await page.route("**/api/v1/meta/languages", (route) =>
    route.fulfill({
      json: {
        languages,
        default_language: language,
        allowed_languages: ["en", "hu"],
        current: language,
      },
    }),
  );
}

/** Empty, or by how much the page is too wide, at which width, and what sticks out furthest. */
export function sideScroll(page: Page): Promise<string> {
  return page.evaluate(() => {
    const { scrollWidth, clientWidth } = document.documentElement;
    if (scrollWidth <= clientWidth) return "";
    const range = document.createRange();
    const ends = [...document.body.querySelectorAll("*")].flatMap((node) => {
      // What an ancestor clips or scrolls does not widen the page.
      for (let up = node.parentElement; up !== null && up !== document.body; up = up.parentElement)
        if (getComputedStyle(up).overflowX !== "visible") return [];
      const boxes = [node.getBoundingClientRect()];
      if (getComputedStyle(node).overflowX === "visible") {
        for (const child of node.childNodes) {
          if (child.nodeType !== Node.TEXT_NODE) continue;
          range.selectNodeContents(child);
          boxes.push(range.getBoundingClientRect());
        }
      }
      return [{ node, end: Math.max(...boxes.map((box) => box.right)) }];
    });
    const furthest = Math.max(...ends.map(({ end }) => end));
    const node = ends.filter(({ end }) => end > furthest - 0.5).at(-1)?.node;
    const label = node?.getAttribute("aria-label") ?? node?.textContent.trim().slice(0, 40) ?? "";
    return (
      `at ${clientWidth}px the page is ${scrollWidth - clientWidth}px too wide: ` +
      `<${node?.localName} class="${node?.getAttribute("class") ?? ""}"> "${label}" ` +
      `in <${node?.closest("nav, header, main, aside")?.localName}> ends at ${Math.round(furthest)}px`
    );
  });
}

export async function expectNoSideScroll(page: Page): Promise<void> {
  // Until the catalog has loaded, long message keys stand in for the text.
  await expect(page.locator("body")).not.toContainText("shell.nav.");
  // Rows become cards at some width: let the page draw once before it is measured.
  await page.evaluate(
    () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
  );
  expect(await sideScroll(page)).toBe("");
  // Every system brings its own font: the layout must have room for a wider
  // one than this machine's, or it only breaks elsewhere. The spacing is the
  // one WCAG 1.4.12 asks every page to bear.
  const wider = await page.addStyleTag({ content: "* { letter-spacing: 0.12em !important }" });
  expect(await sideScroll(page), "with wider letters").toBe("");
  await wider.evaluate((style) => (style as HTMLStyleElement).remove());
}

/** Every visible control offers a 44px target, counting enlarged hit areas (`::after`). */
export async function expectTouchTargets(page: Page): Promise<void> {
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

/** iOS zooms the page when an input with smaller text gets the focus. */
export async function expectNoInputZoom(page: Page): Promise<void> {
  const sizes = await page
    .locator("input:visible, textarea:visible")
    .evaluateAll((inputs) => inputs.map((input) => parseFloat(getComputedStyle(input).fontSize)));
  expect(sizes.length).toBeGreaterThan(0);
  expect(Math.min(...sizes)).toBeGreaterThanOrEqual(16);
}

/** Sign in through the form and land on `path`. */
export async function signInTo(page: Page, path: string): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(path)}`);
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL((url) => url.pathname === path);
}
