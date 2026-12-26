/**
 * A person's data against the live stack (issue #468): the compliance
 * pages send the signed-in token. Neither journey needs file storage (the
 * subject file comes from the database), so it runs where the pilot does.
 */
import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { pilotEmail, pilotPassword, readPilot, signIn } from "./helpers.js";

test("a person's export downloads and an anonymization previews", async ({ page }) => {
  const pilot = readPilot();
  test.skip(pilot.skipped, "no live stack");
  const customer = pilot.customer_id ?? "";
  await signIn(page, pilotEmail(pilot, "Tenant Admin"), pilotPassword());

  await page.goto("/compliance/subject");
  await page.getByLabel("Entity").fill("crm.Customer");
  await page.getByLabel("Document ID").fill(customer);
  await page.getByRole("button", { name: "Export subject data" }).click();
  // The page says who the file is about before it is handed over.
  const named = await page.getByText(/^Record: /).innerText();
  const downloading = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download JSON" }).click();
  const download = await downloading;
  const content = readFileSync(await download.path(), "utf8");
  expect(content).toContain(customer);
  for (const part of named.replace("Record: ", "").split(" — ")) {
    expect(content).toContain(part);
  }

  await page.goto("/compliance/anonymization");
  await page.getByLabel("Entity").fill("crm.Customer");
  await page.getByLabel("Document ID").fill(customer);
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  const preview = page.getByRole("region", { name: "Dry-run preview" });
  await expect(preview).toContainText("crm.Customer: 1 row,");
  await expect(preview).toContainText(named);
});
