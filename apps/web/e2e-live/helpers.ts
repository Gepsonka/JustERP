/**
 * Shared helpers for the live-stack pilot specs (issue #58, #273).
 *
 * The specs drive the flows through the real UI (metadata-driven lists
 * and forms, stable `getByRole`/label selectors, no fixed sleeps):
 * status changes, flow-action buttons, submits and approvals all run
 * through buttons in the form — no direct API call. Stock assertions
 * read the Bin list in the UI (`binQty`), so the specs never mint an
 * Auth token or touch the HTTP API. Auth password travels via
 * `process.env.PILOT_PASSWORD` only.
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page } from "@playwright/test";

const thisDir = dirname(fileURLToPath(import.meta.url));
const outFile = resolve(thisDir, "..", "test-results", "pilot-live.json");

export interface PilotSummary {
  skipped: boolean;
  slug?: string;
  users?: Record<string, string>;
  customer_id?: string;
  supplier_id?: string;
  item_a_name?: string;
  item_b_name?: string;
  warehouse_id?: string;
}

export function readPilot(): PilotSummary {
  try {
    return JSON.parse(readFileSync(outFile, "utf8")) as PilotSummary;
  } catch {
    return { skipped: true };
  }
}

export function pilotEmail(pilot: PilotSummary, role: string): string {
  const email = pilot.users?.[role];
  if (typeof email !== "string" || email === "") throw new Error(`pilot user missing: ${role}`);
  return email;
}

/** Live password: `process.env` only (global setup inherits it to workers); never on disk. */
export function pilotPassword(): string {
  if (process.env.PILOT_PASSWORD !== undefined && process.env.PILOT_PASSWORD !== "") {
    return process.env.PILOT_PASSWORD;
  }
  throw new Error("pilot password missing (set PILOT_PASSWORD)");
}

/** Sign in through the real login form. */
export async function signIn(page: Page, email: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

/** Record id from the current form URL (`/app/{entity}/{id}`). */
export function recordIdFromUrl(url: string): string {
  const id = new URL(url).pathname.split("/").filter(Boolean).pop() ?? "";
  expect(id).not.toBe("");
  expect(id).not.toBe("new");
  return id;
}

/** Submit the open document through the generic form's Submit button. */
export async function submitThroughUi(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Submit", exact: true }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Submit", exact: true }).click();
  await expect(page.getByTitle("Document state: Submitted")).toBeVisible();
}

/**
 * Change a select field (e.g. the quotation `Status`) through the form
 * and save. The option click only sets the widget value; the Save
 * persists it, and the retried assertion waits for the refetched
 * document to render the new state.
 */
export async function setSelectThroughUi(page: Page, field: string, option: string): Promise<void> {
  await page.getByRole("combobox", { name: field, exact: true }).click();
  await page.getByRole("option", { name: option, exact: true }).click();
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("combobox", { name: field, exact: true })).toContainText(option);
}

/** Pick the item of a line by typing its name, then go on to the next cell. */
export async function pickItem(page: Page, row: number, itemName: string): Promise<void> {
  await page.getByRole("combobox", { name: `Item row ${row}`, exact: true }).focus();
  await page.keyboard.type(itemName);
  await expect(page.getByRole("option", { name: itemName })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByLabel(`Item row ${row}`, { exact: true })).toContainText(itemName);
  await expect(page.getByLabel(`Quantity row ${row}`, { exact: true })).toBeFocused();
}

/**
 * Bin balance for one item in the pilot warehouse, read from the Bin
 * list in the UI. The list columns are warehouse, item, quantity, so
 * the last cell of the item's row carries the balance.
 */
export async function binQty(page: Page, itemName: string): Promise<number> {
  await page.goto("/app/inventory.Bin");
  await expect(page.getByRole("columnheader", { name: "Quantity" })).toBeVisible();
  // Counting before the items have their names would take a slow (or failed)
  // answer for "no stock".
  const cell = page.getByRole("table").getByRole("cell");
  await expect(cell.first()).toBeVisible();
  await expect(cell.filter({ hasText: /^(…|Could not load)$/ })).toHaveCount(0);
  const row = page.getByRole("row").filter({ hasText: itemName });
  // No row yet (e.g. an item never received): the balance is zero.
  if ((await row.count()) === 0) return 0;
  await expect(row).toBeVisible();
  const cells = await row.getByRole("cell").allTextContents();
  // Warehouse and item show their names, so the numeric balance cell is
  // unambiguous; commas match the grouping the list may apply.
  const numeric = cells
    .map((cell) => cell.trim())
    .filter((cell) => cell !== "" && /^[\d,.\s]+$/.test(cell));
  expect(numeric.length).toBeGreaterThan(0);
  const qty = Number(numeric[numeric.length - 1]?.replace(/,/g, ""));
  expect(Number.isFinite(qty)).toBe(true);
  return qty;
}
