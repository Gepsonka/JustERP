/**
 * Live purchase-to-receipt flow (issue #58).
 *
 * Pilot tenant seeded by the global setup. The purchase order is
 * created in the real form, submitted for approval and approved as the
 * second user (Purchase Manager) through the workflow buttons in the
 * form — proving the multi-user approval in the UI. `make-receipt`
 * goes through the real HTTP API (no receive UI exists); the drafted
 * receipt submits through the form's own Submit button, and the
 * completed order and the raised bin are verified back in the UI. Stock
 * assertions are relative (`after == before + 10`) so a CI retry
 * against already received stock still passes. Skipped cleanly when the
 * stack is absent.
 */
import { expect, test } from "@playwright/test";
import {
  apiCall,
  authToken,
  pilotEmail,
  pilotPassword,
  readPilot,
  recordIdFromUrl,
  signIn,
  submitThroughUi,
} from "./helpers.js";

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

test("pilot purchase to receipt", async ({ page, request }) => {
  const pilot = readPilot();
  test.skip(pilot.skipped, "live Supabase stack absent");
  if (pilot.users === undefined) throw new Error("pilot users missing");
  if (pilot.item_b_id === undefined || pilot.warehouse_id === undefined) {
    throw new Error("pilot masters missing");
  }

  const password = pilotPassword();
  const buyerEmail = pilotEmail(pilot, "Purchase User");
  const managerEmail = pilotEmail(pilot, "Purchase Manager");
  const managerToken = await authToken(request, managerEmail, password);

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
  await page.getByLabel("Item row 1").fill(pilot.item_b_id);
  await page.getByLabel("Quantity row 1").fill("10");
  await page.getByLabel("Rate row 1").fill("100");
  await page.getByRole("button", { name: "Save" }).click();
  // Totals are server-side (formatted with the currency decimals).
  await expect(page.getByLabel("Grand total")).toHaveValue("1,000.00");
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

  // Draft the receipt through the API (no make-receipt UI), then
  // submit it through the form's own Submit button.
  const made = await apiCall(
    request,
    managerToken,
    "POST",
    `/api/v1/purchasing/orders/${orderId}/make-receipt`,
    { warehouse: pilot.warehouse_id },
  );
  expect(made.status, made.text).toBe(201);
  const receipt = (made.json as { receipt: { id: string } }).receipt;
  // Relative stock assertion so a retry against received stock passes.
  const before = await apiCall(
    request,
    managerToken,
    "GET",
    `/api/v1/inventory/stock?item=${pilot.item_b_id}&warehouse=${pilot.warehouse_id}`,
  );
  expect(before.status, before.text).toBe(200);
  const beforeQty = Number((before.json as { qty: string }).qty);
  await page.goto(`/app/purchasing.PurchaseReceipt/${receipt.id}`);
  await submitThroughUi(page);

  // The order reads Completed back in the UI and the Bin row for the
  // received item carries the raised quantity.
  await page.goto(`/app/purchasing.PurchaseOrder/${orderId}`);
  await expect(page.getByRole("combobox", { name: "Status", exact: true })).toContainText(
    "Completed",
  );
  await page.goto("/app/inventory.Bin");
  await expect(page.getByRole("columnheader", { name: "Quantity" })).toBeVisible();
  const binRow = page.getByRole("row", { name: new RegExp(pilot.item_b_id) });
  await expect(
    binRow.getByRole("cell", { name: String(beforeQty + 10), exact: true }),
  ).toBeVisible();
  const after = await apiCall(
    request,
    managerToken,
    "GET",
    `/api/v1/inventory/stock?item=${pilot.item_b_id}&warehouse=${pilot.warehouse_id}`,
  );
  expect(after.status, after.text).toBe(200);
  expect(Number((after.json as { qty: string }).qty)).toBe(beforeQty + 10);
});
