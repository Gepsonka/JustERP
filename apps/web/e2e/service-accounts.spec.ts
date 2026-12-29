import type { ServiceAccount, ServiceAccountRecordType } from "@justerp/engine";
import type { Locator, Page, Route } from "@playwright/test";
import { customerMeta } from "../src/test/fixtures.js";
import { stubAuth } from "./auth-stubs.js";
import { stubFrontendModulesEmpty } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

const SECRET = "jerp_sa_e2e-shown-only-once";
const HINT = "once";

const RECORD_TYPES: ServiceAccountRecordType[] = [
  {
    entity: "sales.SalesOrder",
    module: "sales",
    module_label: "Sales",
    label: "Sales orders",
    actions: ["read", "create", "write", "submit"],
    field_levels: [],
    links: ["test.Customer"],
  },
  {
    entity: "test.Customer",
    module: "test",
    module_label: "Contacts",
    label: "Customers",
    actions: ["read", "create"],
    field_levels: [],
    links: [],
  },
];

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/** The API of service accounts with a memory, and what the shell asks for. */
async function installBackend(page: Page): Promise<ServiceAccount[]> {
  const accounts: ServiceAccount[] = [];
  await stubAuth(page);
  await page.route("**/api/v1/me", (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", (route) => json(route, 404, { title: "not found" }));
  await stubFrontendModulesEmpty(page);
  await page.route("**/api/v1/meta/test.Customer", (route) => json(route, 200, customerMeta));
  await page.route("**/api/v1/meta/navigation", (route) => json(route, 200, { navigation: [] }));
  await page.route("**/api/v1/meta/theme/mode", (route) => json(route, 200, { mode: "system" }));
  await page.route("**/api/v1/modules**", (route) => json(route, 200, []));
  const customer = { id: "customer-1", name: "CUST-1", customer_name: "Blue Bakery" };
  await page.route("**/api/v1/resource/test.Customer**", (route) =>
    json(route, 200, { items: [customer], next_cursor: null }),
  );
  await page.route("**/api/v1/resource/test.Customer/search**", (route) =>
    json(route, 200, { items: [customer] }),
  );

  const base = "**/api/v1/access/service-accounts";
  await page.route(base, (route) => {
    if (route.request().method() === "GET") return json(route, 200, { items: accounts });
    const input = route.request().postDataJSON() as Partial<ServiceAccount>;
    const created: ServiceAccount = {
      id: "account-1",
      user_id: "identity-1",
      name: input.name ?? "",
      description: null,
      enabled: true,
      scopes: input.scopes ?? [],
      limits: input.limits ?? [],
      granted_by: "user-1",
      granted_by_name: "Ada Admin",
      granted_by_left: false,
      not_in_effect: {},
      secrets: [],
      created_at: "2026-03-01T08:00:00Z",
      version: 1,
    };
    accounts.push(created);
    return json(route, 201, created);
  });
  await page.route(`${base}/record-types`, (route) => json(route, 200, { items: RECORD_TYPES }));
  await page.route(`${base}/account-1/secrets`, (route) => {
    accounts[0]?.secrets.push({
      id: "secret-1",
      hint: HINT,
      created_at: "2026-03-01T08:00:00Z",
      created_by: "user-1",
      created_by_name: "Ada Admin",
      created_by_left: false,
      not_in_effect: {},
      expires_at: null,
      last_used_at: null,
    });
    return json(route, 201, {
      id: "secret-1",
      client_id: "account-1",
      client_secret: SECRET,
      expires_at: null,
    });
  });
  await page.route(`${base}/account-1/secrets/secret-1`, (route) => {
    if (accounts[0] !== undefined) accounts[0].secrets = [];
    return route.fulfill({ status: 204, body: "" });
  });
  return accounts;
}

/** What the select shows is not cut off, its arrow (about 20 px) included. */
async function expectTextFits(select: Locator): Promise<void> {
  const spare = await select.evaluate((box: HTMLSelectElement) => {
    const style = getComputedStyle(box);
    const text = document.createElement("span");
    text.style.cssText = "position:absolute;white-space:pre";
    text.style.font = style.font;
    text.textContent = box.selectedOptions[0]?.label ?? "";
    document.body.append(text);
    const { width } = text.getBoundingClientRect();
    text.remove();
    return (
      box.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - width - 20
    );
  });
  expect(spare).toBeGreaterThanOrEqual(0);
}

/** Nothing sticks out to the side: a phone scrolls down only. */
async function expectNoSidewaysScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

for (const { device, viewport } of [
  { device: "a desktop", viewport: { width: 1280, height: 800 } },
  { device: "a phone", viewport: { width: 375, height: 812 } },
]) {
  test.describe(`on ${device}`, () => {
    test.use({ viewport });

    test("an account is created, its secret shown once and taken back", async ({ page }) => {
      const accounts = await installBackend(page);
      await page.goto(`/login?next=${encodeURIComponent("/app/admin/access/service-accounts")}`);
      await page.getByLabel(/email/i).fill("test@example.com");
      await page.getByLabel(/password/i).fill("secret");
      await page.getByRole("button", { name: "Sign in" }).click();

      // Create: one record type, limited to one customer.
      await page.getByRole("button", { name: "New account" }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByLabel("Name").fill("Web shop");
      await dialog.getByLabel("Add a record type").selectOption("Sales orders");
      await dialog.getByRole("button", { name: "Add" }).click();
      await dialog.getByRole("group", { name: "Sales orders" }).getByLabel("Create").click();
      await dialog.getByLabel("Limit to records of").selectOption("Customers");
      await dialog.getByLabel("Record", { exact: true }).fill("Blue");
      await dialog.getByRole("button", { name: /Blue Bakery/ }).click();
      await expect(dialog.getByRole("button", { name: "Remove Blue Bakery" })).toBeVisible();
      await expectNoSidewaysScroll(page);
      await dialog.getByRole("button", { name: "Save account" }).click();

      await expect(page.getByRole("button", { name: "New account" })).toBeFocused();
      const card = page.getByRole("region", { name: "Web shop" });
      await expect(card).toContainText("Sales orders: Read and Create");
      expect(accounts[0]).toMatchObject({
        scopes: [{ entity: "sales.SalesOrder", actions: ["read", "create"] }],
        limits: [{ entity: "test.Customer", values: ["customer-1"] }],
      });

      // The secret is on the screen once; a click beside it or Escape doesn't lose it.
      await card.getByRole("button", { name: "Issue a secret" }).click();
      const secret = page.getByLabel("Client secret", { exact: true });
      await expect(secret).toHaveValue(SECRET);
      await page.mouse.click(5, 5);
      await page.keyboard.press("Escape");
      await expect(secret).toHaveValue(SECRET);
      expect(await page.content()).toContain(SECRET);
      await expectNoSidewaysScroll(page);
      await page.getByRole("button", { name: "I have stored it" }).click();
      await expect(secret).toHaveCount(0);
      await expect(card.getByRole("button", { name: "Issue a secret" })).toBeFocused();
      await expect(card).toContainText(`…${HINT}`);
      expect(await page.content()).not.toContain(SECRET);
      await page.reload();
      await card.getByRole("button", { name: "1 secret" }).click();
      await expect(card).toContainText(`…${HINT}`);
      expect(await page.content()).not.toContain(SECRET);

      // Take it back.
      await card.getByRole("button", { name: `Revoke the secret ending in ${HINT}` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Revoke" }).click();
      await expect(card).not.toContainText(`…${HINT}`);
      await expect(card.getByRole("button", { name: "0 secrets" })).toBeFocused();
      expect(accounts[0]?.secrets).toEqual([]);
      await expectNoSidewaysScroll(page);
    });
  });
}

/** Hungarian has the longest texts, and real type names are longer than those above. */
test.describe("in Hungarian on phones", () => {
  test.use({ locale: "hu-HU" });

  for (const width of [320, 375, 430]) {
    test(`the dialog fits into ${width} px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 812 });
      await installBackend(page);
      const long = RECORD_TYPES.map((type) => ({
        ...type,
        label: `${type.label} – beszerzési ajánlatkérés tételei`,
      }));
      // One of the longest names there is.
      const real = { ...RECORD_TYPES[1], entity: "test.Entry", label: "Bankszámlakivonat-tétel" };
      const items = [...long, real];
      await page.route("**/api/v1/access/service-accounts/record-types", (route) =>
        json(route, 200, { items }),
      );
      await page.goto(`/login?next=${encodeURIComponent("/app/admin/access/service-accounts")}`);
      await page.getByLabel(/email|e-mail/i).fill("test@example.com");
      await page.getByLabel(/jelszó/i).fill("secret");
      await page.getByRole("button", { name: "Bejelentkezés" }).click();
      await page.getByRole("button", { name: "Új fiók" }).click();

      const dialog = page.getByRole("dialog");
      const save = dialog.getByRole("button", { name: "Fiók mentése" });
      const overflow = () => dialog.evaluate((box) => box.scrollWidth - box.clientWidth);
      await dialog.getByLabel("Név").fill("Webáruház");
      expect(await overflow()).toBeLessThanOrEqual(0);
      const types = dialog.locator("#scope-add");
      await expectTextFits(types);
      await types.selectOption("test.Entry");
      await expectTextFits(types);
      await types.selectOption("sales.SalesOrder");
      await save.click();
      await expect(dialog.getByRole("alert")).toContainText("még nincs hozzáadva");
      expect(await overflow()).toBeLessThanOrEqual(0);
      await dialog.getByRole("button", { name: "Hozzáadás" }).click();

      // The search keeps the focus and the form when Enter is pressed.
      await dialog.locator("#limit-entity").selectOption("test.Customer");
      await save.click();
      await expect(dialog.getByRole("alert")).toContainText("Nincs kiválasztott rekord");
      const search = dialog.locator("#limit-value");
      await expect(search).toBeFocused();
      await search.fill("Blue");
      await expect(dialog.getByRole("button", { name: /Blue Bakery/ })).toBeVisible();
      await search.press("Enter");
      await expect(dialog.getByText("Blue Bakery")).toBeVisible();
      await expect(search).toBeFocused();
      expect(await overflow()).toBeLessThanOrEqual(0);
      await expectNoSidewaysScroll(page);
    });
  }
});
