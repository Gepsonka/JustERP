/**
 * Answers that get lost on the way from the real API (issue #421): from a
 * quotation to its delivery, where every document and every change exists once
 * and nobody is told that somebody else changed their record.
 */
import { expect, test, type Page } from "@playwright/test";
import { cutNext, type Cut, type CutRequest } from "../e2e/broken-connection.js";
import {
  pickItem,
  pilotEmail,
  pilotPassword,
  readPilot,
  recordIdFromUrl,
  signIn,
} from "./helpers.js";
import { moneyValue } from "./money.js";

const QUOTATION = /\/resource\/sales\.Quotation\/[^/]+$/;
const UNANSWERED = /not known whether this went through/;

async function saveAndLose(page: Page, cut: Cut): Promise<CutRequest> {
  const lost = await cutNext(page, "PATCH", QUOTATION, cut);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText(UNANSWERED)).toBeVisible();
  return lost;
}

async function expectSaved(page: Page, total: string): Promise<void> {
  await expect(page.getByLabel("Grand total")).toHaveValue(moneyValue(total));
  await expect(page.getByText(UNANSWERED)).toBeHidden();
  await expect(page.getByText(/changed by someone else/)).toBeHidden();
}

async function madeId(lost: CutRequest): Promise<string> {
  return ((await (await lost.answer).json()) as { id: string }).id;
}

test("a quotation becomes one order and one delivery on a bad connection", async ({ page }) => {
  test.slow();
  const pilot = readPilot();
  test.skip(pilot.skipped, "live stack absent");
  if (pilot.item_a_name === undefined || pilot.warehouse_id === undefined) {
    throw new Error("pilot masters missing");
  }
  await signIn(page, pilotEmail(pilot, "Sales User"), pilotPassword());
  await page.goto("/app/sales.Quotation/new?valid_until=2027-06-30");
  await page.getByRole("combobox", { name: "Customer", exact: true }).click();
  await page.getByRole("combobox", { name: "Search Customer" }).fill("Pilot Customer");
  await page
    .getByRole("option", { name: /Pilot Customer/ })
    .first()
    .click();
  await page.getByRole("button", { name: "Add row" }).click();
  await pickItem(page, 1, pilot.item_a_name);
  const quantity = page.getByLabel("Quantity row 1");
  await quantity.fill("3");

  // The new record, whose answer breaks off, takes what was changed since.
  const created = await cutNext(page, "POST", /\/resource\/sales\.Quotation$/, "body");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText(UNANSWERED)).toBeVisible();
  await quantity.fill("4");
  await page.getByRole("button", { name: "Try again" }).click();
  await page.waitForURL(/\/app\/sales\.Quotation\/(?!new)[^/]+$/);
  expect(recordIdFromUrl(page.url())).toBe(await madeId(created));
  await expectSaved(page, "170.00");

  // Changes of the rows: the totals move the version further than one save does.
  await quantity.fill("5");
  await (
    await saveAndLose(page, "after")
  ).answer;
  await quantity.fill("3");
  await page.getByRole("button", { name: "Save" }).click();
  await expectSaved(page, "127.50");
  await quantity.fill("2");
  const late = await saveAndLose(page, "late");
  await quantity.fill("3");
  await page.getByRole("button", { name: "Save" }).click();
  await expectSaved(page, "127.50");
  late.arrive();
  expect((await late.answer).status).toBe(422);
  for (const status of ["Sent", "Accepted"]) {
    await page.getByRole("combobox", { name: "Status", exact: true }).click();
    await page.getByRole("option", { name: status, exact: true }).click();
    await saveAndLose(page, "gateway");
    // An API that is down says nothing about the first attempt either.
    await page.route(QUOTATION, (route) => route.fulfill({ status: 503 }), { times: 1 });
    const refused = page.waitForResponse((response) => response.status() === 503);
    await page.getByRole("button", { name: "Try again" }).click();
    await refused;
    await expect(page.getByRole("button", { name: "Try again" })).toBeEnabled();
    await expect(page.getByText(UNANSWERED)).toBeVisible();
    await page.getByRole("button", { name: "Try again" }).click();
    await expectSaved(page, "127.50");
  }
  await page.reload();
  await expect(quantity).toHaveValue(/^3/);

  // A comment written differently is another comment; the first one stays.
  const activity = page.getByRole("form", { name: "Add a comment" });
  const comment = activity.getByRole("textbox", { name: "Write a comment" });
  const posted = await cutNext(page, "POST", /\/comments$/, "body");
  await comment.fill("Call them on Monday");
  await activity.getByRole("button", { name: "Comment", exact: true }).click();
  expect((await posted.answer).status).toBe(201);
  await expect(page.getByText(UNANSWERED)).toBeVisible();
  await comment.fill("Call them on Tuesday");
  await activity.getByRole("button", { name: "Comment", exact: true }).click();
  await expect(comment).toHaveValue("");
  await page.reload();
  await expect(page.getByText("Call them on Monday")).toHaveCount(1);
  await expect(page.getByText("Call them on Tuesday")).toHaveCount(1);

  // One order, however often the button is pressed.
  const order = await cutNext(page, "POST", /\/make-order$/, "after");
  await page.getByRole("button", { name: "Create Sales Order", exact: true }).click();
  await expect(page.getByText(UNANSWERED)).toBeVisible();
  await page.getByRole("button", { name: "Create Sales Order", exact: true }).click();
  await page.waitForURL(/\/app\/sales\.SalesOrder\/[^/]+$/);
  expect(recordIdFromUrl(page.url())).toBe(await madeId(order));

  // The order is submitted once, and locked until that is known.
  await cutNext(page, "POST", /\/actions\/submit$/, "body");
  await page.getByRole("button", { name: "Submit", exact: true }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: "Submit", exact: true }).click();
  await expect(page.getByText(UNANSWERED)).toBeVisible();
  await expect(page.getByTestId("form-lock-reason")).toContainText("last action went through");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByTitle("Document state: Submitted")).toBeVisible();

  // The first request for a delivery arrives after the second.
  await page.getByRole("button", { name: "Create Delivery Note", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Warehouse").selectOption(pilot.warehouse_id);
  const delivery = await cutNext(page, "POST", /\/make-delivery$/, "late");
  await dialog.getByRole("button", { name: "Create delivery note", exact: true }).click();
  await expect(dialog.getByText(UNANSWERED)).toBeVisible();
  await dialog.getByRole("button", { name: "Create delivery note", exact: true }).click();
  await page.waitForURL(/\/app\/sales\.DeliveryNote\/[^/]+$/);
  delivery.arrive();
  expect(await madeId(delivery)).toBe(recordIdFromUrl(page.url()));
});
