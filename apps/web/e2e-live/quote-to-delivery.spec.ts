/**
 * Live quote-to-delivery flow (issues #58, #273).
 *
 * Pilot tenant seeded by the global setup (strict modules, masters via
 * the API). The quotation is created in the real form (login, lists,
 * line items with the seeded item id — table link cells are plain text
 * inputs, so the id is typed directly). Status changes (`Sent` /
 * `Accepted`) go through the form's own Status field, conversion
 * (`Create Sales Order`) and delivery (`Create Delivery Note`) through
 * the module buttons in the `{entity}.form.actions` slot, and the order
 * and the delivery submit through the generic form's own Submit button.
 * Every step is verified back in the UI. Stock assertions are relative
 * (`after == before - 3`, read from the Bin list) so a CI retry against
 * already consumed stock still passes. Skipped cleanly when the stack
 * environment is absent. No direct API call anywhere in the flow.
 */
import { expect, test } from "@playwright/test";
import {
  binQty,
  pilotEmail,
  pilotPassword,
  readPilot,
  recordIdFromUrl,
  setSelectThroughUi,
  signIn,
  submitThroughUi,
} from "./helpers.js";
import { moneyValue } from "./money.js";

test("pilot quote to delivery", async ({ page }) => {
  const pilot = readPilot();
  test.skip(pilot.skipped, "live stack absent");
  if (pilot.users === undefined) throw new Error("pilot users missing");
  if (pilot.item_a_id === undefined || pilot.warehouse_id === undefined) {
    throw new Error("pilot masters missing");
  }

  const password = pilotPassword();
  const salesEmail = pilotEmail(pilot, "Sales User");

  // Sign in as the Sales User through the real login form.
  await signIn(page, salesEmail, password);

  // Create the quotation in the form: customer via the link search,
  // date prefilled via the new-form query param, one line with the
  // seeded item.
  await page.goto("/app/sales.Quotation/new?valid_until=2027-06-30");
  const customerBox = page.getByRole("combobox", { name: "Customer", exact: true });
  await expect(customerBox).toBeVisible();
  await customerBox.click();
  await page.getByRole("combobox", { name: "Search Customer" }).fill("Pilot Customer");
  await page
    .getByRole("option", { name: /Pilot Customer/ })
    .first()
    .click();
  await page.getByRole("button", { name: "Add row" }).click();
  await page.getByLabel("Item row 1").fill(pilot.item_a_id);
  await page.getByLabel("Quantity row 1").fill("3");
  await page.getByRole("button", { name: "Save" }).click();
  // The rate defaulted from the price list; header totals are exact
  // (server-formatted with the currency decimals, displayed with the
  // currency symbol by the locale-aware money input, #323).
  await expect(page.getByLabel("Grand total")).toHaveValue(moneyValue("127.50"));
  await page.waitForURL(/\/app\/sales\.Quotation\/[^/]+$/);
  const quoteId = recordIdFromUrl(page.url());

  // Accept the quote (Draft -> Sent -> Accepted) through the form's own
  // Status field. Plain field saves keep the cached document (the header
  // badge and the slot props read it), so reload for server truth — the
  // same reload the pre-#273 spec ran after its API PATCHes.
  await setSelectThroughUi(page, "Status", "Sent");
  await setSelectThroughUi(page, "Status", "Accepted");
  await page.reload();
  await expect(page.getByRole("combobox", { name: "Status", exact: true })).toContainText(
    "Accepted",
  );
  await expect(page.getByTitle("Status: Accepted")).toBeVisible();

  // Convert through the module button (no conversion API call), then
  // submit the order through the form's own Submit button. Creation
  // navigates to the new draft order.
  await page.goto(`/app/sales.Quotation/${quoteId}`);
  await expect(page.getByTitle("Status: Accepted")).toBeVisible();
  await page.getByRole("button", { name: "Create Sales Order", exact: true }).click();
  await page.waitForURL(/\/app\/sales\.SalesOrder\/[^/]+$/);
  const orderId = recordIdFromUrl(page.url());
  await expect(page.getByLabel("Grand total")).toHaveValue(moneyValue("127.50"));
  await submitThroughUi(page);

  // Relative stock assertion so a retry against consumed stock passes.
  const beforeQty = await binQty(page, pilot.item_a_id);

  // Deliver through the module button: the dialog ships everything
  // still open, and creation navigates to the new draft note.
  await page.goto(`/app/sales.SalesOrder/${orderId}`);
  await page.getByRole("button", { name: "Create Delivery Note", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("Warehouse").selectOption(pilot.warehouse_id);
  await dialog.getByRole("button", { name: "Create delivery note", exact: true }).click();
  await page.waitForURL(/\/app\/sales\.DeliveryNote\/[^/]+$/);
  // Submit the delivery through the form's own Submit button.
  await submitThroughUi(page);

  // See the stock back in the UI: the order reads Completed and the
  // Bin row for the shipped item carries the lowered quantity.
  await page.goto(`/app/sales.SalesOrder/${orderId}`);
  await expect(page.getByRole("combobox", { name: "Status", exact: true })).toContainText(
    "Completed",
  );
  const afterQty = await binQty(page, pilot.item_a_id);
  expect(afterQty).toBe(beforeQty - 3);
});
