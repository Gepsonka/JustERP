/**
 * Live quote-to-delivery flow (issue #58).
 *
 * Pilot tenant seeded by the global setup (strict modules, masters via
 * the API). The quotation is created in the real form (login, lists,
 * line items with the seeded item id — table link cells are plain text
 * inputs, so the id is typed directly). Status changes (`Sent` /
 * `Accepted`), `submit`, `make-order` and `make-delivery` go through
 * the real HTTP API with explicitly fetched versions: the generic form
 * has no Submit/Cancel buttons and no module contributes the
 * conversion panels yet (follow-up #272/#273). Every step is verified
 * back in the UI. Stock assertions are relative (`after == before - 3`)
 * so a CI retry against already consumed stock still passes. Skipped
 * cleanly when the stack environment is absent.
 */
import { expect, test } from "@playwright/test";
import { apiCall, authToken, pilotEmail, pilotPassword, readPilot, signIn } from "./helpers.js";

/** Record id from the current form URL (`/app/{entity}/{id}`). */
function recordIdFromUrl(url: string): string {
  const id = new URL(url).pathname.split("/").filter(Boolean).pop() ?? "";
  expect(id).not.toBe("");
  expect(id).not.toBe("new");
  return id;
}

test("pilot quote to delivery", async ({ page, request }) => {
  const pilot = readPilot();
  test.skip(pilot.skipped, "live Supabase stack absent");
  if (pilot.users === undefined) throw new Error("pilot users missing");
  if (pilot.item_a_id === undefined || pilot.warehouse_id === undefined) {
    throw new Error("pilot masters missing");
  }

  const password = pilotPassword();
  const salesEmail = pilotEmail(pilot, "Sales User");
  const token = await authToken(request, salesEmail, password);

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
  // (the UI trims trailing zeros, the API keeps them: see below).
  await expect(page.getByLabel("Grand total")).toHaveValue("127.5");
  await page.waitForURL(/\/app\/sales\.Quotation\/[^/]+$/);
  const quoteId = recordIdFromUrl(page.url());

  // Accept the quote (Draft -> Sent -> Accepted) through the API with
  // explicitly fetched versions, then verify back in the UI.
  for (const status of ["Sent", "Accepted"]) {
    const current = await apiCall(
      request,
      token,
      "GET",
      `/api/v1/resource/sales.Quotation/${quoteId}`,
    );
    expect(current.status, current.text).toBe(200);
    const version = (current.json as { version: number }).version;
    const patched = await apiCall(
      request,
      token,
      "PATCH",
      `/api/v1/resource/sales.Quotation/${quoteId}`,
      {
        version,
        status,
      },
    );
    expect(patched.status, patched.text).toBe(200);
  }
  await page.reload();
  await expect(page.getByRole("combobox", { name: "Status", exact: true })).toContainText(
    "Accepted",
  );

  // Convert, submit, deliver and submit the delivery through the API:
  // no conversion or submit buttons exist in the UI yet (follow-up).
  const madeOrder = await apiCall(
    request,
    token,
    "POST",
    `/api/v1/sales/quotations/${quoteId}/make-order`,
    {},
  );
  expect(madeOrder.status, madeOrder.text).toBe(201);
  const order = madeOrder.json as { id: string; version: number; grand_total: string };
  expect(order.grand_total).toBe("127.50");
  const submitted = await apiCall(
    request,
    token,
    "POST",
    `/api/v1/resource/sales.SalesOrder/${order.id}/actions/submit`,
    { version: order.version },
  );
  expect(submitted.status, submitted.text).toBe(200);
  const madeDelivery = await apiCall(
    request,
    token,
    "POST",
    `/api/v1/sales/orders/${order.id}/make-delivery`,
    { warehouse: pilot.warehouse_id },
  );
  expect(madeDelivery.status, madeDelivery.text).toBe(201);
  const note = madeDelivery.json as { id: string; version: number };

  // Relative stock assertion so a retry against consumed stock passes.
  const before = await apiCall(
    request,
    token,
    "GET",
    `/api/v1/inventory/stock?item=${pilot.item_a_id}&warehouse=${pilot.warehouse_id}`,
  );
  expect(before.status, before.text).toBe(200);
  const beforeQty = Number((before.json as { qty: string }).qty);
  const shipped = await apiCall(
    request,
    token,
    "POST",
    `/api/v1/resource/sales.DeliveryNote/${note.id}/actions/submit`,
    { version: note.version },
  );
  expect(shipped.status, shipped.text).toBe(200);

  // See the stock back in the UI: the order reads Completed and the
  // balance list loads (exact bins asserted via the API below: the
  // list renders link titles, not raw quantities, in this build).
  await page.goto(`/app/sales.SalesOrder/${order.id}`);
  await expect(page.getByRole("combobox", { name: "Status", exact: true })).toContainText(
    "Completed",
  );
  await page.goto("/app/inventory.Bin");
  await expect(page.getByRole("columnheader", { name: "Quantity" })).toBeVisible();
  const after = await apiCall(
    request,
    token,
    "GET",
    `/api/v1/inventory/stock?item=${pilot.item_a_id}&warehouse=${pilot.warehouse_id}`,
  );
  expect(after.status, after.text).toBe(200);
  expect(Number((after.json as { qty: string }).qty)).toBe(beforeQty - 3);
});
