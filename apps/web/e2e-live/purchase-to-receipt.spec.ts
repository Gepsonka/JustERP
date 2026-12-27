/**
 * Live purchase-to-receipt flow (issues #58, #273).
 *
 * Pilot tenant seeded by the global setup. The purchase order is
 * created in the real form, submitted for approval and approved as the
 * second user (Purchase Manager) through the workflow buttons in the
 * form — proving the multi-user approval in the UI. `Create Receipt`
 * goes through the module button in the `{entity}.form.actions` slot;
 * the drafted receipt submits through the form's own Submit button, and
 * the completed order and the raised bin are verified back in the UI.
 * Stock assertions are relative (`after == before + 10`, read from the
 * Bin list) so a CI retry against already received stock still passes.
 * Skipped cleanly when the stack is absent. No direct API call anywhere
 * in the flow.
 */
import { expect, test } from "@playwright/test";
import {
  binQty,
  pickItem,
  pilotEmail,
  pilotPassword,
  readPilot,
  recordIdFromUrl,
  signIn,
  submitThroughUi,
} from "./helpers.js";
import { moneyValue } from "./money.js";

/** Sign the browser out by dropping the session, then sign in as another user. */
async function signInAs(
  page: Parameters<typeof signIn>[0],
  email: string,
  password: string,
): Promise<void> {
  // The login page redirects while signed in, so clear the buyer
  // session first (no sign-out UI is exercised here).
  await page.context().clearCookies();
  await page.goto("/login");
  await page.evaluate(() => localStorage.clear());
  await page.goto("/login");
  await signIn(page, email, password);
}

test("pilot purchase to receipt", async ({ page }) => {
  const pilot = readPilot();
  test.skip(pilot.skipped, "live stack absent");
  if (pilot.users === undefined) throw new Error("pilot users missing");
  if (pilot.item_b_name === undefined || pilot.warehouse_id === undefined) {
    throw new Error("pilot masters missing");
  }

  const password = pilotPassword();
  const buyerEmail = pilotEmail(pilot, "Purchase User");
  const managerEmail = pilotEmail(pilot, "Purchase Manager");

  // Sign in as the Purchase User and create the order in the form.
  await signIn(page, buyerEmail, password);
  // Prefill the required date via the new-form query param (no date-picker clicks).
  await page.goto("/app/purchasing.PurchaseOrder/new?order_date=2026-03-01");
  const supplierBox = page.getByRole("combobox", { name: "Supplier", exact: true });
  await expect(supplierBox).toBeVisible();
  await supplierBox.click();
  await page.getByRole("combobox", { name: "Search Supplier" }).fill("Pilot Supplier");
  await page
    .getByRole("option", { name: /Pilot Supplier/ })
    .first()
    .click();
  await page.getByRole("button", { name: "Add row" }).click();
  await pickItem(page, 1, pilot.item_b_name);
  await page.getByLabel("Quantity row 1").fill("10");
  await page.getByLabel("Rate row 1").fill("100");
  await page.getByRole("button", { name: "Save" }).click();
  // Totals are server-side (formatted with the currency decimals).
  await expect(page.getByLabel("Grand total")).toHaveValue(moneyValue("1,000.00"));
  await page.waitForURL(/\/app\/purchasing\.PurchaseOrder\/[^/]+$/);
  const orderId = recordIdFromUrl(page.url());

  // Submit for approval as the buyer: the workflow button is in the UI.
  const submitButton = page.getByRole("button", { name: "Submit for Approval" });
  await expect(submitButton).toBeVisible();
  await submitButton.click();
  // Pending Approval is the workflow state in the header badge (the
  // Status field itself stays Draft until approval).
  await expect(page.getByTitle("Status: Pending Approval")).toBeVisible();

  // Approve as the second user (Purchase Manager) through the UI.
  await signInAs(page, managerEmail, password);
  await page.goto(`/app/purchasing.PurchaseOrder/${orderId}`);
  const approveButton = page.getByRole("button", { name: "Approve", exact: true });
  await expect(approveButton).toBeVisible();
  await approveButton.click();
  await expect(page.getByTitle("Status: Approved")).toBeVisible();

  // Draft the receipt through the module button (no receive API call):
  // creation navigates to the new draft receipt.
  await page.getByRole("button", { name: "Create Receipt", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("Warehouse").selectOption(pilot.warehouse_id);
  await dialog.getByRole("button", { name: "Create receipt", exact: true }).click();
  await page.waitForURL(/\/app\/purchasing\.PurchaseReceipt\/[^/]+$/);
  const receiptId = recordIdFromUrl(page.url());
  // Relative stock assertion so a retry against received stock passes.
  const beforeQty = await binQty(page, pilot.item_b_name);
  // Submit the receipt through the form's own Submit button.
  await page.goto(`/app/purchasing.PurchaseReceipt/${receiptId}`);
  await submitThroughUi(page);

  // The order reads Completed back in the UI and the Bin row for the
  // received item carries the raised quantity.
  await page.goto(`/app/purchasing.PurchaseOrder/${orderId}`);
  await expect(page.getByRole("combobox", { name: "Status", exact: true })).toContainText(
    "Completed",
  );
  const afterQty = await binQty(page, pilot.item_b_name);
  expect(afterQty).toBe(beforeQty + 10);
});
