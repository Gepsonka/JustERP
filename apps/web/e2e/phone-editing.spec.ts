/**
 * What goes wrong while editing on a phone (issue #108): input must survive
 * the Back button, a reload and a turned phone, and a failed save must be
 * seen from wherever the user pressed Save.
 */
import type { Locator, Page } from "@playwright/test";
import { ITEM, ORDER, orderFormView } from "../src/test/orderFixtures.js";
import { KERNEL_FEATURES_ON, stubFeatureVerdicts } from "./fixtures.js";
import { expect, test } from "./hermetic.js";
import { expectAccessible, expectNoSideScroll, installOrders, signInTo } from "./order-backend.js";

const RECORD = `/app/${ORDER}/order-1`;
const PHONE = { width: 375, height: 667 };

test.use({ viewport: PHONE, hasTouch: true, isMobile: true });

async function boxOf(target: Locator) {
  const box = await target.boundingBox();
  if (box === null) throw new Error("not on the page");
  return box;
}

/** The shell in `language`; the records' own labels stay English. */
async function speak(page: Page, language: string): Promise<void> {
  const languages = [
    { code: "en", name: "English", english_name: "English", direction: "ltr" },
    { code: "hu", name: "Magyar", english_name: "Hungarian", direction: "ltr" },
  ];
  await page.route("**/api/v1/meta/languages", (route) =>
    route.fulfill({
      json: {
        languages,
        default_language: language,
        allowed_languages: ["en", "hu"],
        current: language,
      },
    }),
  );
}

async function openFirstRow(page: Page) {
  await page.getByRole("button", { name: /Edit row 1/ }).tap();
  const sheet = page.getByRole("dialog", { name: /Lines: row/ });
  await expect(sheet).toBeVisible();
  return sheet;
}

test("Back closes the row, then asks before the form's changes are lost", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, `/app/${ORDER}`);
  await page.getByRole("link", { name: /ORD-0001/ }).tap();
  const sheet = await openFirstRow(page);
  await sheet.getByRole("textbox", { name: /Quantity/ }).fill("6");

  await page.goBack();
  await expect(sheet).toBeHidden();
  await expect(page).toHaveURL(new RegExp(`${RECORD}$`));
  await expect(page.getByRole("button", { name: /Edit row 1/ })).toContainText("Quantity 6");

  await page.goBack();
  const question = page.getByRole("alertdialog", { name: "Leave without saving?" });
  await expect(question).toBeVisible();
  await expectAccessible(page);
  await question.getByRole("button", { name: "Keep editing" }).tap();
  await expect(question).toBeHidden();
  await expect(page.getByRole("button", { name: /Edit row 1/ })).toContainText("Quantity 6");

  await page.getByRole("link", { name: "Home" }).tap();
  await question.getByRole("button", { name: "Leave" }).tap();
  await expect(page).toHaveURL(/\/$/);
});

test("reloading asks only while there are unsaved changes", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, RECORD);
  const asked: string[] = [];
  page.on("dialog", (dialog) => {
    asked.push(dialog.type());
    void dialog.accept();
  });

  await page.getByRole("textbox", { name: "Reference" }).tap();
  await page.reload();
  expect(asked).toEqual([]);

  await page.getByRole("textbox", { name: "Reference" }).fill("Changed");
  await page.reload();
  expect(asked).toEqual(["beforeunload"]);
});

test("a failed save is in view, whatever the scroll position", async ({ page }) => {
  const backend = await installOrders(page);
  await signInTo(page, RECORD);
  const save = page.getByRole("button", { name: "Save" });
  const toEnd = () => page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));

  const sheet = await openFirstRow(page);
  await sheet.getByRole("textbox", { name: /Quantity/ }).fill("");
  await sheet.getByRole("button", { name: "Done" }).tap();
  await toEnd();
  await save.tap();
  const row = page.getByRole("button", { name: /Edit row 1/ });
  await expect(row).toBeInViewport({ ratio: 1 });
  await expect(row).toContainText("Quantity is required");
  await expectAccessible(page);
  await row.tap();
  await sheet.getByRole("textbox", { name: /Quantity/ }).fill("4");
  await sheet.getByRole("button", { name: "Done" }).tap();

  await page.getByRole("textbox", { name: "Reference" }).fill("Changed");
  backend.refuse = { status: 422, body: { title: "The period is closed" } };
  await toEnd();
  await save.tap();
  const message = page.getByRole("alert").filter({ hasText: "The period is closed" });
  await expect(message).toBeInViewport({ ratio: 1 });
  await expect(message).toBeFocused();

  backend.refuse = { status: 409, body: { title: "modified concurrently" } };
  await toEnd();
  await save.tap();
  await expect(page.getByRole("alertdialog", { name: /changed by someone else/ })).toBeInViewport({
    ratio: 1,
  });
});

test("a turned phone keeps the open row and what is typed", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, RECORD);
  const sheet = await openFirstRow(page);
  const quantity = sheet.getByRole("textbox", { name: /Quantity/ });
  await quantity.fill("88");

  await page.setViewportSize({ width: 932, height: 430 });
  await expect(quantity).toHaveValue("88");
  await sheet.getByRole("button", { name: "Done" }).tap();
  await expect(page.getByLabel("Quantity row 1")).toHaveValue("88");
});

test("each fact shows once on a small screen", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, `/app/${ORDER}`);
  await expect(page.getByRole("link", { name: /ORD-0001/ })).toBeVisible();
  await expect(page.getByRole("link", { name: "New Order" })).toBeVisible();
  await expect(page.getByRole("button", { name: "New", exact: true })).toBeHidden();

  await page.getByRole("link", { name: /ORD-0001/ }).tap();
  await expect(page.getByRole("heading", { name: "ORD-0001" })).toBeVisible();
  const shown = page.getByText("ORD-0001", { exact: true }).filter({ visible: true });
  await expect(shown).toHaveCount(1);
  await expect(page.getByRole("banner")).toContainText("Orders");
});

test("an administrator's full toolbar fits every phone width", async ({ page }) => {
  // A tenant admin also has Import, Export and Customize.
  await installOrders(page, "light", { roles: ["Tenant Admin", "Sales User"] });
  await signInTo(page, `/app/${ORDER}`);
  for (const path of [
    `/app/${ORDER}?view=list`,
    `/app/${ORDER}?view=kanban`,
    `/app/${ORDER}?view=calendar`,
    `/app/${ORDER}/new`,
    RECORD,
  ]) {
    await page.goto(path);
    const buttons = path.endsWith("list") ? ["Customize", "Import", "Export"] : ["Customize"];
    for (const width of [320, 375, 430, 767]) {
      await page.setViewportSize({ width, height: 667 });
      for (const name of buttons) {
        await expect(page.getByRole("button", { name })).toBeInViewport({ ratio: 1 });
      }
      await expectNoSideScroll(page);
    }
  }
});

test("short screens get their space back", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, RECORD);
  await expect(page.getByRole("group", { name: "Form actions" })).toBeInViewport();
  await page.setViewportSize({ width: 568, height: 320 });
  await page.evaluate(() => window.scrollTo(0, 300));
  // Only the tab bar stays: the title and the form's actions scroll along.
  await expect(page.getByRole("banner")).not.toBeInViewport();
  await expect(page.getByRole("group", { name: "Form actions" })).not.toBeInViewport();
});

test("a dialog taller than the screen scrolls inside it", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, RECORD);
  await page.getByRole("button", { name: "Approve" }).tap();
  const dialog = page.getByRole("dialog", { name: "Approve" });
  await expect(dialog).toBeVisible();
  await page.setViewportSize({ width: 375, height: 260 });
  // Once its entrance animation is over, all of it is on the screen.
  await expect(dialog).toBeInViewport({ ratio: 1 });
  await dialog.getByLabel("Comment").fill("Fine by me");
  await dialog.getByRole("button", { name: "Confirm" }).tap();
  await expect(page.getByTitle("Status: Approved")).toBeVisible();
});

test("large text and a long action at 320 px fit", async ({ page }) => {
  await installOrders(page, "light", { transition: "Zur Überprüfung zurückweisen" });
  await signInTo(page, RECORD);
  await page.setViewportSize({ width: 320, height: 667 });
  await page.addStyleTag({ content: "html { font-size: 200% }" });
  await expect(page.getByRole("button", { name: "Save" })).toBeVisible();
  await expectNoSideScroll(page);
});

test("the Saved message leaves the form's actions free", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, RECORD);
  await page.getByRole("textbox", { name: "Reference" }).fill("Changed");
  await page.getByRole("button", { name: "Save" }).tap();
  const message = page.locator("[data-sonner-toast]");
  await expect(message).toBeInViewport({ ratio: 1 });
  const bar = await boxOf(page.getByRole("group", { name: "Form actions" }));
  await expect
    .poll(async () => (await boxOf(message)).y + (await boxOf(message)).height)
    .toBeLessThanOrEqual(bar.y);
});

for (const language of ["en", "hu"]) {
  test(`a date is as tall as its neighbours in large text, and the page not too wide (${language})`, async ({
    page,
  }) => {
    await installOrders(page);
    await stubFeatureVerdicts(page, [
      ...KERNEL_FEATURES_ON,
      // One more tab in the bottom bar.
      { id: "notifications.inbox", available: true, provider: "notifications" },
    ]);
    await page.route("**/api/v1/notifications**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }),
    );
    await page.route("**/api/v1/notifications/unread-count", (route) =>
      route.fulfill({ json: { count: 0 } }),
    );
    await speak(page, language);
    await signInTo(page, RECORD);
    const home = language === "hu" ? "Kezdőlap" : "Home";
    const alerts = language === "hu" ? "Riasztások" : "Alerts";
    const bar = page.getByRole("navigation").filter({ hasText: home });
    await expect(bar.getByRole("button", { name: alerts })).toBeVisible();
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    const reference = await boxOf(page.getByRole("textbox", { name: "Reference" }));
    expect((await boxOf(page.getByLabel("Order date").first())).height).toBeCloseTo(
      reference.height,
      0,
    );
    // Every system brings its own font: Verdana, and DejaVu Sans on Linux, are the wide ones.
    const wide = 'font-family: Verdana, "DejaVu Sans" !important;';
    const spaced = "letter-spacing: 0.2em !important;";
    for (const style of ["", wide, spaced, wide + spaced]) {
      const added = await page.addStyleTag({ content: `* { ${style} }` });
      for (const width of [320, 375, 768]) {
        await page.setViewportSize({ width, height: 900 });
        await expectNoSideScroll(page);
        if (width === 768) continue; // no bottom bar there
        for (const tab of await bar.locator("a, button").all()) {
          const box = await boxOf(tab);
          expect(box.x + box.width, (await tab.textContent()) ?? "").toBeLessThan(width + 0.5);
        }
      }
      await added.evaluate((node) => (node as HTMLStyleElement).remove());
    }
  });
}

test("a very long link title keeps its clear button beside it", async ({ page }) => {
  const backend = await installOrders(page);
  Object.assign(backend.orders[0] ?? {}, { main_item: "item-bolt" });
  const item = { field: { id: "f_item", field: "main_item" } };
  const layout = [{ section: { id: "sec_main", label: "Main" }, children: [item] }];
  await page.route(`**/${ORDER}/views/form*`, (route) =>
    route.fulfill({ json: { ...orderFormView, layout } }),
  );
  const bolt = { id: "item-bolt", name: "ITEM-1", item_name: "A bolt with a name ".repeat(12) };
  for (const items of [`**/resource/${ITEM}**`, `**/resource/${ITEM}/*`]) {
    await page.route(items, (route) => route.fulfill({ json: { ...bolt, items: [bolt] } }));
  }
  await signInTo(page, RECORD);
  const clear = page.getByRole("button", { name: "Clear Main item" });
  await expect(page.getByRole("combobox", { name: "Main item" })).toContainText("A bolt with");
  for (const width of [320, 768]) {
    await page.setViewportSize({ width, height: 900 });
    const title = await boxOf(page.getByRole("combobox", { name: "Main item" }));
    expect(title.x + title.width).toBeLessThanOrEqual((await boxOf(clear)).x);
    await expectNoSideScroll(page);
  }
});

test.describe("with reduced motion", () => {
  test.use({ contextOptions: { reducedMotion: "reduce" } });

  test("sheets appear at once and still go away", async ({ page }) => {
    await installOrders(page);
    await signInTo(page, RECORD);
    const sheet = await openFirstRow(page);
    const duration = await sheet.evaluate((node) =>
      parseFloat(getComputedStyle(node).animationDuration),
    );
    expect(duration).toBeLessThan(0.01);
    await sheet.getByRole("button", { name: "Done" }).tap();
    await expect(sheet).toBeHidden();
  });
});

test("the row menu is accessible, and Back closes it", async ({ page }) => {
  await installOrders(page);
  await signInTo(page, `/app/${ORDER}`);
  await page.getByRole("link", { name: /ORD-0001/ }).tap();
  await page.getByRole("button", { name: "Actions for row 1" }).tap();
  await expect(page.getByRole("menuitem", { name: "Move down" })).toBeVisible();
  // Radix hides the page behind an open menu from screen readers.
  await expectAccessible(page, { part: '[role="menu"]' });
  // Back closes the menu and stays on the record.
  await page.goBack();
  await expect(page.getByRole("menu")).toBeHidden();
  await expect(page).toHaveURL(new RegExp(`${RECORD}$`));
});
