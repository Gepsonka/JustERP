/**
 * A save whose answer gets lost (issue #421): nobody knows whether it went
 * through, so trying again must neither make a second record nor lose what
 * was typed in the meantime.
 */
import { ORDER } from "../src/test/orderFixtures.js";
import { expect, test } from "./hermetic.js";
import { expectAccessible, expectNoSideScroll, installOrders, signInTo } from "./order-backend.js";

test.use({ viewport: { width: 375, height: 667 }, hasTouch: true, isMobile: true });

test("a new record is created once, with what was typed after the first attempt", async ({
  page,
}) => {
  const backend = await installOrders(page);
  const before = backend.orders.length;
  const stored = new Map<string, { body: string; id: string }>();
  await page.route(`**/api/v1/resource/${ORDER}`, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const key = (await route.request().allHeaders())["idempotency-key"] ?? "";
    const body = route.request().postData() ?? "";
    const known = stored.get(key);
    if (known === undefined) {
      const id = `new-${stored.size + 1}`;
      stored.set(key, { body, id });
      const values = JSON.parse(body) as Record<string, unknown>;
      const mine = { modified_by: "user-1", workflow_state: "Draft", lines: [], docstatus: 0 };
      backend.orders.push({ ...values, ...mine, id, name: "ORD-0009", version: 1 });
      return route.abort("connectionreset");
    }
    if (known.body !== body) {
      const errors = [{ field: "Idempotency-Key", message: "key was already used" }];
      return route.fulfill({ status: 422, json: { title: "used", errors } });
    }
    return route.fulfill({
      status: 201,
      headers: { "Idempotent-Replay": "true" },
      json: backend.orders.find((order) => order.id === known.id),
    });
  });
  await signInTo(page, `/app/${ORDER}/new`);

  const reference = page.getByRole("textbox", { name: "Reference" });
  await reference.fill("First");
  await page.getByRole("button", { name: "Save" }).tap();
  const again = page.getByRole("button", { name: "Try again" });
  await expect(again).toBeInViewport();
  await expect(page.getByText(/it is not known whether this went through/)).toBeVisible();
  await expectNoSideScroll(page);
  await expectAccessible(page);

  await reference.fill("Second");
  await again.tap();

  await expect(page).toHaveURL(new RegExp(`${ORDER}/new-1$`));
  await expect(reference).toHaveValue("Second");
  expect(backend.orders).toHaveLength(before + 1);
  expect(backend.orders.at(-1)).toMatchObject({ id: "new-1", version: 2 });
  await expect(page.getByText(/changed by someone else/)).toBeHidden();
});
