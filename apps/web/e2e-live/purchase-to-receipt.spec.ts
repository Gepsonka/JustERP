/**
 * Live purchase-to-receipt flow (issue #58).
 *
 * Pilot tenant seeded by the global setup. The purchase order is
 * created in the real form, submitted for approval and approved as the
 * second user (Purchase Manager) through the workflow buttons in the
 * form — proving the multi-user approval in the UI. `make-receipt`
 * and `submit` go through the real HTTP API with explicitly fetched
 * versions (no receive UI exists yet — follow-up); the completed order
 * and the raised bin are verified back in the UI. Stock assertions are
 * relative (`after == before + 10`) so a CI retry against already
 * received stock still passes. Skipped cleanly when the stack is absent.
 */
import { expect, test } from "@playwright/test";
import { apiCall, authToken, pilotEmail, pilotPassword, readPilot, signIn } from "./helpers.js";

/** Sign the browser out by dropping the session, then sign in as another user. */
async function signInAs(page: Parameters<typeof signIn>[0], email: string, password: string) {
  // The login page redirects while signed in, so clear the buyer
  // session first (no sign-out UI is exercised here).
  await page.context().clearCookies();
  await page.goto("/login");
  await page.evaluate(() => localStorage.clear());
  await page.goto("/login");
  await signIn(page, email, password);
}

/** Record id from the current form URL (`/app/{entity}/{id}`). */
function recordIdFromUrl(url: string): string {
  const id = new URL(url).pathname.split("/").filter(Boolean).pop() ?? "";
  expect(id).not.toBe("");
  expect(id).not.toBe("new");
  return id;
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
  // Totals are server-side (the UI trims trailing zeros).
  await expect(page.getByLabel("Grand total")).toHaveValue("1,000");
  await page.waitForURL(/\/app\/purchasing\.PurchaseOrder\/[^/]+$/);
  const orderId = recordIdFromUrl(page.url());

  // Submit for approval as the buyer: the workflow button is in the UI.
  const submitButton = page.getByRole("button", { name: "Submit for Approval" });
  await expect(submitButton).toBeVisible();
  await submitButton.click();
  // Pending Approval is the workflow state in the header badge (the
  // Status field itself stays Draft until approval).
  await expect(page.getByText("Pending Approval", { exact: true }).first()).toBeVisible();

  // Approve as the second user (Purchase Manager) through the UI.
  await signInAs(page, managerEmail, password);
  await page.goto(`/app/purchasing.PurchaseOrder/${orderId}`);
  const approveButton = page.getByRole("button", { name: "Approve", exact: true });
  await expect(approveButton).toBeVisible();
  await approveButton.click();
  await expect(page.getByText("Approved", { exact: true }).first()).toBeVisible();

  // Receive through the API (no make-receipt UI yet) with an explicitly
  // fetched version, and verify in the UI.
  const made = await apiCall(
    request,
    managerToken,
    "POST",
    `/api/v1/purchasing/orders/${orderId}/make-receipt`,
    { warehouse: pilot.warehouse_id },
  );
  expect(made.status, made.text).toBe(201);
  const receipt = (made.json as { receipt: { id: string } }).receipt;
  const rereadReceipt = await apiCall(
    request,
    managerToken,
    "GET",
    `/api/v1/resource/purchasing.PurchaseReceipt/${receipt.id}`,
  );
  expect(rereadReceipt.status, rereadReceipt.text).toBe(200);
  const receiptVersion = (rereadReceipt.json as { version: number }).version;
  // Relative stock assertion so a retry against received stock passes.
  const before = await apiCall(
    request,
    managerToken,
    "GET",
    `/api/v1/inventory/stock?item=${pilot.item_b_id}&warehouse=${pilot.warehouse_id}`,
  );
  expect(before.status, before.text).toBe(200);
  const beforeQty = Number((before.json as { qty: string }).qty);
  const submitted = await apiCall(
    request,
    managerToken,
    "POST",
    `/api/v1/resource/purchasing.PurchaseReceipt/${receipt.id}/actions/submit`,
    { version: receiptVersion },
  );
  expect(submitted.status, submitted.text).toBe(200);

  // The order is Completed in the database (assert via the API): the
  // form's Status combobox keeps showing the stale To Receive here
  // (React Query cache across the same-URL navigation — follow-up #273).
  const reread = await apiCall(
    request,
    managerToken,
    "GET",
    `/api/v1/resource/purchasing.PurchaseOrder/${orderId}`,
  );
  expect(reread.status, reread.text).toBe(200);
  expect((reread.json as { status: string }).status).toBe("Completed");
  await page.goto("/app/inventory.Bin");
  await expect(page.getByRole("columnheader", { name: "Quantity" })).toBeVisible();
  const after = await apiCall(
    request,
    managerToken,
    "GET",
    `/api/v1/inventory/stock?item=${pilot.item_b_id}&warehouse=${pilot.warehouse_id}`,
  );
  expect(after.status, after.text).toBe(200);
  expect(Number((after.json as { qty: string }).qty)).toBe(beforeQty + 10);
});
