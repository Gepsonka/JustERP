/** A save with the keyboard leaves the focus where it was (issue #538). */
import type { Page } from "@playwright/test";
import { ORDER } from "../src/test/orderFixtures.js";
import { expect, test } from "./hermetic.js";
import { installOrders, signInTo } from "./order-backend.js";

const reference = (page: Page) => page.getByRole("textbox", { name: "Reference" });
const save = (page: Page) => page.getByRole("button", { name: "Save", exact: true });

test("the focus is on Save again once it is through", async ({ page }) => {
  const backend = await installOrders(page);
  await signInTo(page, `/app/${ORDER}/${String(backend.orders[0]?.id)}`);
  await reference(page).fill("PO-77");
  await save(page).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Saved", { exact: true }).first()).toBeVisible();
  await expect(save(page)).toBeFocused();
  await reference(page).fill("PO-78");
  await expect(reference(page)).toBeFocused();
});

test("after a refused save it is on the field to correct", async ({ page }) => {
  const backend = await installOrders(page);
  await signInTo(page, `/app/${ORDER}/${String(backend.orders[0]?.id)}`);
  const errors = [{ field: "reference", message: "is taken" }];
  backend.refuse = { status: 400, body: { title: "Invalid", detail: "Invalid", errors } };
  await reference(page).fill("PO-77");
  await save(page).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("is taken").first()).toBeVisible();
  await expect(reference(page)).toBeFocused();
});
