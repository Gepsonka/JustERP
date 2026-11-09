import { type Page } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { installBackend, signIn } from "./link-backend.js";

async function expectLinkFlow(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 800 });
  const errors: string[] = [];
  page.on("console", (message) => {
    // The mocked 400 on save logs a resource-level error; the app handles
    // it and renders the field error, so only app errors count here.
    if (
      message.type() === "error" &&
      !message.text().includes("/realtime/v1/websocket") &&
      !message.text().startsWith("Failed to load resource")
    ) {
      errors.push(message.text());
    }
  });
  await installBackend(page);
  await signIn(page);

  // A stored link shows the resolved title, not the raw UUID. The list
  // renders a table on desktop and cards on mobile (see ListView).
  if (width < 768) {
    await page.getByRole("link", { name: "Globex" }).click();
  } else {
    await page.getByRole("row", { name: /Globex/ }).click();
  }
  await expect(page.getByRole("combobox", { name: "Primary contact", exact: true })).toContainText(
    "Acme",
  );

  // Back to the list, then client-side to the new-record form.
  await page.getByRole("link", { name: "Back to Customer" }).click();
  if (width < 768) {
    await page.getByRole("link", { name: "New Customer" }).click();
  } else {
    await page.getByRole("button", { name: "New", exact: true }).click();
  }
  const trigger = page.getByRole("combobox", { name: "Primary contact", exact: true });
  await expect(trigger).toBeVisible();
  await trigger.click();
  await expect(page.getByText("Type to search")).toBeVisible();

  const box = page.getByRole("combobox", { name: "Search Primary contact" });
  await box.fill("ac");
  const option = page.getByRole("option", { name: /Acme/ });
  await expect(option).toBeVisible();
  // The naming-series name renders next to the title.
  await expect(page.getByText("CUST-00001")).toBeVisible();
  await option.click();
  await expect(trigger).toContainText("Acme");

  // A query matching nothing renders the empty state, not a blank list:
  // cross-tenant or hidden records never reach the dropdown.
  await trigger.click();
  await page.getByRole("combobox", { name: "Search Primary contact" }).fill("zzz");
  await expect(page.getByText("No matches")).toBeVisible();
  await page.keyboard.press("Escape");

  // Saving with a rejected link renders the server's field error.
  await page.getByRole("textbox", { name: "Customer name" }).fill("Initech");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("Primary contact does not exist.");

  // Keyboard: arrows move, Enter picks, Escape closes.
  await trigger.click();
  const search = page.getByRole("combobox", { name: "Search Primary contact" });
  await search.fill("ac");
  await expect(page.getByRole("option", { name: /Acme/ })).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(trigger).toContainText("Acme");

  expect(errors).toEqual([]);
}

test("link widget searches, selects and surfaces the field error on desktop (light)", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "light" });
  await expectLinkFlow(page, 1280);
});

test("link widget searches, selects and surfaces the field error on desktop (dark)", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await expectLinkFlow(page, 1280);
});

test("link widget searches, selects and surfaces the field error at 375px (light)", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "light" });
  await expectLinkFlow(page, 375);
});

test("link widget searches, selects and surfaces the field error at 375px (dark)", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await expectLinkFlow(page, 375);
});
