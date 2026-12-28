/**
 * Entering order lines on a desktop screen with the keyboard alone
 * (issue #414): items by name, five rows, one corrected, one removed, saved.
 */
import { readFileSync } from "node:fs";
import type { Locator, Page } from "@playwright/test";
import { ITEM, ORDER, orderFormView, orderMeta } from "../src/test/orderFixtures.js";
import { expect, test } from "./hermetic.js";
import { expectAccessible, expectNoSideScroll, installOrders, speak } from "./order-backend.js";

test.use({ viewport: { width: 1280, height: 900 } });

/** The form view puts the item first, though the entity starts with the amount. */
async function showItemFirst(page: Page): Promise<void> {
  const columns = ["item", "qty", "amount"].map((field) => ({
    column: { id: `c_${field}`, field },
  }));
  const lines = { field: { id: "f_lines", field: "lines" }, children: columns };
  await page.route(`**/api/v1/meta/${ORDER}/views/form**`, (route) =>
    route.fulfill({ json: { ...orderFormView, layout: [lines] } }),
  );
}

/** No answer before the test says so: as slow as a server can be. */
async function holdSearches(page: Page): Promise<() => void> {
  let answer = (): void => undefined;
  const answered = new Promise<void>((resolve) => (answer = resolve));
  await page.route(`**/api/v1/resource/${ITEM}/search**`, async (route) => {
    await answered;
    await route.fallback();
  });
  return () => answer();
}

/** The form without the shell around it. */
const FORM = { part: "main" };

/** Types part of an item's name; the only match is taken on the way to Quantity. */
async function enterLine(page: Page, row: number, item: string, quantity: string): Promise<void> {
  await expect(page.getByLabel(`Item row ${row}`, { exact: true })).toBeFocused();
  await page.keyboard.type(item);
  await expect(page.getByRole("option")).toHaveCount(1);
  await page.keyboard.press("Tab");
  await expect(page.getByLabel(`Quantity row ${row}`, { exact: true })).toBeFocused();
  await page.keyboard.type(quantity);
}

for (const scheme of ["light", "dark"] as const) {
  test(`enter five order lines with the keyboard (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    const backend = await installOrders(page, scheme, { signedIn: true });
    await showItemFirst(page);
    await page.goto(`/app/${ORDER}/order-2`);

    // An empty table is ready to be typed into.
    const grid = page.getByRole("grid", { name: "Lines" });
    await expect(grid.getByLabel("Item row 1", { exact: true })).toBeVisible();
    await expectAccessible(page, FORM);
    await page.getByLabel("Item row 1", { exact: true }).focus();

    const lines = [
      ["bolt", "4"],
      ["nut", "10"],
      ["bolt", "2.5"],
      ["nut", "7"],
      ["bolt", "99"],
    ] as const;
    for (const [index, [item, quantity]] of lines.entries()) {
      await enterLine(page, index + 1, item, quantity);
      await page.keyboard.press("Enter");
    }

    // Escape leaves the sixth row, which was never part of the order.
    await expect(page.getByLabel("Item row 6", { exact: true })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByLabel("Item row 6", { exact: true })).toHaveCount(0);
    await expect(page.getByLabel("Item row 5", { exact: true })).toBeFocused();

    // Row 5 goes above row 4, and is then removed.
    await page.keyboard.press("Alt+ArrowUp");
    await expect(page.getByLabel("Quantity row 4", { exact: true })).toHaveValue("99");
    await expect(page.getByLabel("Item row 4", { exact: true })).toBeFocused();
    await page.keyboard.press("Control+Shift+Backspace");
    await expect(page.getByLabel("Item row 5", { exact: true })).toHaveCount(0);

    // The row menu, without a mouse.
    await page.keyboard.press("Shift+F10");
    await expect(page.getByRole("menuitem", { name: /Duplicate/ })).toBeVisible();
    await expectAccessible(page, { part: "[role=menu]" });
    await page.keyboard.press("Escape");
    await expect(page.getByLabel("Item row 4", { exact: true })).toBeFocused();

    await expect(grid).toContainText("Bolt M8");
    await expect(page.locator("main")).not.toContainText("item-bolt");
    await expectNoSideScroll(page);
    await expectAccessible(page, FORM);

    await page.getByRole("button", { name: "Save" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByLabel("Unsaved changes")).toHaveCount(0);
    expect(backend.orders[1]?.lines).toMatchObject([
      { item: "item-bolt", qty: "4" },
      { item: "item-nut", qty: "10" },
      { item: "item-bolt", qty: "2.5" },
      { item: "item-nut", qty: "7" },
    ]);
  });
}

test("a refused row says so once, at the cell", async ({ page }) => {
  const backend = await installOrders(page, "light", { signedIn: true });
  backend.refuse = {
    status: 400,
    body: {
      title: "Invalid request",
      detail: "Invalid order: Invalid lines[1].qty: must not be negative.",
      errors: [{ field: "lines[1]", message: "Invalid lines[1].qty: must not be negative." }],
    },
  };
  await page.goto(`/app/${ORDER}/order-1`);
  const quantity = page.getByLabel("Quantity row 2", { exact: true });
  await quantity.fill("-3");
  await page.getByRole("button", { name: "Save" }).click();

  await expect(quantity).toBeFocused();
  await expect(page.getByRole("alert")).toHaveText("Row 2, Quantity: must not be negative.");
  await expect(page.locator("main")).not.toContainText("lines[1]");
  await expectAccessible(page, FORM);
});

test("a column's help text widens nothing and is a click away", async ({ page }) => {
  await installOrders(page, "light", { signedIn: true });
  await page.goto(`/app/${ORDER}/order-1`);
  const grid = page.getByRole("grid", { name: "Lines" });
  const widths = async (): Promise<number[]> =>
    grid
      .getByRole("columnheader")
      .evaluateAll((heads) => heads.map((head) => head.getBoundingClientRect().width));
  await expect(grid.getByLabel("Item row 1", { exact: true })).toHaveText("Bolt M8");
  const without = await widths();

  const help = `Count the boxes, not the pieces inside. ${"x".repeat(120)}`;
  await page.route(`**/api/v1/meta/${ORDER}`, (route) =>
    route.fulfill({
      json: {
        ...orderMeta,
        fields: orderMeta.fields.map((field) =>
          field.name !== "lines"
            ? field
            : {
                ...field,
                options: {
                  fields: field.options?.fields?.map((column) =>
                    column.name === "qty" ? { ...column, options: { help } } : column,
                  ),
                },
              },
        ),
      },
    }),
  );
  await page.reload();
  await expect(grid.getByLabel("Item row 1", { exact: true })).toHaveText("Bolt M8");
  expect(await widths()).toEqual(without);
  await expect(grid.getByLabel("Quantity row 1", { exact: true })).toHaveAccessibleDescription(
    help,
  );

  await grid.getByRole("button", { name: "Quantity" }).click();
  await expect(page.getByRole("dialog", { name: "Quantity" })).toHaveText(help);
  await expectAccessible(page, FORM);
  await expectNoSideScroll(page);
});

test("a cell the keyboard reaches is never under the row actions", async ({ page }) => {
  await installOrders(page, "light", { signedIn: true });
  // More columns than fit: the table scrolls, and the row actions stay at its right edge.
  const added = Array.from({ length: 12 }, (_, index) => ({
    name: `x_note_${index + 1}`,
    type: "data",
    label: `Note ${index + 1}`,
  }));
  await page.route(`**/api/v1/meta/${ORDER}`, (route) =>
    route.fulfill({
      json: {
        ...orderMeta,
        fields: orderMeta.fields.map((field) =>
          field.name !== "lines"
            ? field
            : { ...field, options: { fields: [...(field.options?.fields ?? []), ...added] } },
        ),
      },
    }),
  );
  await page.goto(`/app/${ORDER}/order-1`);
  const grid = page.getByRole("grid", { name: "Lines" });
  await grid.getByLabel("Quantity row 1", { exact: true }).focus();
  const actions = grid.locator("thead th").last();

  for (let index = 1; index <= added.length; index += 1) {
    await page.keyboard.press("Tab");
    const cell = grid.getByLabel(`Note ${index} row 1`, { exact: true });
    await expect(cell).toBeFocused();
    const right = await cell.evaluate((element) => element.getBoundingClientRect().right);
    const edge = await actions.evaluate((element) => element.getBoundingClientRect().left);
    expect(right, `Note ${index}`).toBeLessThanOrEqual(edge + 1);
  }
});

test("rows take the whole width of a section with two columns", async ({ page }) => {
  await installOrders(page, "light", { signedIn: true });
  // What a form without a view of its own looks like: every field in one section.
  const children = ["reference", "currency_code", "lines"].map((field) => ({
    field: { id: `f_${field}`, field },
  }));
  await page.route(`**/api/v1/meta/${ORDER}/views/form**`, (route) =>
    route.fulfill({
      json: { ...orderFormView, layout: [{ section: { id: "s", columns: 2 }, children }] },
    }),
  );
  await page.goto(`/app/${ORDER}/order-1`);
  const widthOf = async (name: string): Promise<number> =>
    (await page.getByLabel(name, { exact: true }).boundingBox())?.width ?? 0;
  await expect(page.getByRole("grid", { name: "Lines" })).toBeVisible();
  expect(await widthOf("Lines")).toBeGreaterThan(
    (await widthOf("Reference")) + (await widthOf("Currency")),
  );
});

test("typing goes on while the item search still runs, and Save waits for it", async ({ page }) => {
  const backend = await installOrders(page, "light", { signedIn: true });
  await showItemFirst(page);
  const answer = await holdSearches(page);
  await page.goto(`/app/${ORDER}/order-2`);
  await page.getByLabel("Item row 1", { exact: true }).focus();
  for (const keys of ["bolt", "Tab", "4", "Enter", "nut", "Tab", "10"]) {
    await (/^[A-Z]/.test(keys) ? page.keyboard.press(keys) : page.keyboard.type(keys));
  }

  // Every key went where it belongs, and the names wait as they were typed.
  await expect(page.getByLabel("Quantity row 1", { exact: true })).toHaveValue("4");
  await expect(page.getByLabel("Quantity row 2", { exact: true })).toHaveValue("10");
  await expect(page.getByLabel("Quantity row 2", { exact: true })).toBeFocused();
  await expect(page.getByLabel("Item row 1", { exact: true })).toHaveText("bolt");

  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByLabel("Quantity row 1", { exact: true })).toBeDisabled();
  expect(backend.orders[1]?.lines).toEqual([]);
  answer();

  await expect(page.getByLabel("Unsaved changes")).toHaveCount(0);
  expect(backend.orders[1]?.lines).toMatchObject([
    { item: "item-bolt", qty: "4" },
    { item: "item-nut", qty: "10" },
  ]);
});

test("a late answer finds the rows as they are, and Discard calls a waiting save off", async ({
  page,
}) => {
  const backend = await installOrders(page, "light", { signedIn: true });
  const tab = (id: string, field: string): object => ({
    tab: { id, label: id },
    children: [{ field: { id: `f_${field}`, field } }],
  });
  const tabs = { tab: { id: "root" }, children: [tab("Rows", "lines"), tab("More", "reference")] };
  await page.route(`**/api/v1/meta/${ORDER}/views/form**`, (route) =>
    route.fulfill({ json: { ...orderFormView, layout: [tabs] } }),
  );
  const answer = await holdSearches(page);
  await page.goto(`/app/${ORDER}/order-1`);
  const item = page.getByLabel("Item row 1", { exact: true });
  const quantity = page.getByLabel("Quantity row 2", { exact: true });
  const before = structuredClone(backend.orders[0]?.lines);

  await item.focus();
  await page.keyboard.type("nut");
  await page.keyboard.press("Tab");
  await quantity.fill("55");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("button", { name: "Saving…" })).toBeDisabled();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(item).toHaveText("Bolt M8");
  await expect(page.getByRole("button", { name: "Save" })).toBeEnabled();

  await item.focus();
  await page.keyboard.type("nut");
  // A click elsewhere keeps the text as Tab does.
  await page.getByRole("tab", { name: "More" }).click();
  await expect(page.getByLabel("Reference")).toBeVisible();
  await page.getByRole("tab", { name: "Rows" }).click();
  await expect(item).toHaveText("nut");
  await quantity.fill("77");
  answer();
  await expect(item).toHaveText("Nut M8");
  await expect(quantity).toHaveValue("77");
  expect(backend.orders[0]?.lines).toEqual(before);

  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByLabel("Unsaved changes")).toHaveCount(0);
  expect(backend.orders[0]?.lines).toMatchObject([
    { item: "item-nut", qty: "4" },
    { item: "item-nut", qty: "77" },
  ]);
});

test("a name typed again right after Escape is not lost", async ({ page }) => {
  await installOrders(page, "light", { signedIn: true });
  await showItemFirst(page);
  await page.goto(`/app/${ORDER}/order-1`);
  const item = page.getByLabel("Item row 1", { exact: true });
  await expect(item).toHaveText("Bolt M8");
  // The closed list fades out for as long as the test needs.
  await page.addStyleTag({
    content: "[data-radix-popper-content-wrapper] * { animation-duration: 30s !important }",
  });
  await item.focus();
  await page.keyboard.type("bo");
  await page.keyboard.press("Escape");
  await expect(item).toBeFocused();
  await page.keyboard.type("nut");
  await page.keyboard.press("Tab");
  await expect(item).toHaveText("Nut M8");
});

const FONTS = [
  "color: inherit",
  "font-family: Verdana, 'DejaVu Sans', sans-serif !important",
  "font-family: 'Arial Narrow', 'Liberation Sans Narrow', sans-serif !important",
  "letter-spacing: 0.12em !important",
  "letter-spacing: 0.2em !important",
  "letter-spacing: -0.05em !important",
];

/** The totals of a real sales order, under the names that it has in `language`. */
async function installSalesTotals(page: Page, language: string): Promise<string[]> {
  const catalog = new URL(
    `../../../modules/sales/src/erp_sales/i18n/${language}.json`,
    import.meta.url,
  );
  const texts = JSON.parse(readFileSync(catalog, "utf8")) as Record<string, string>;
  const names = ["subtotal", "discount_total", "tax_total", "grand_total"];
  const totals = names.map((name) => {
    const label = texts[`sales.SalesOrder.fields.${name}.label`];
    if (label === undefined) throw new Error(`no ${language} label for ${name}`);
    return { name, type: "currency", label };
  });
  const fields = [...orderMeta.fields.filter(({ name }) => !names.includes(name)), ...totals];
  const section = {
    section: { id: "sec_totals", label: "Totals" },
    children: names.map((name) => ({ field: { id: `f_${name}`, field: name } })),
  };
  await page.route(`**/api/v1/meta/${ORDER}`, (route) =>
    route.fulfill({ json: { ...orderMeta, fields } }),
  );
  await page.route(`**/api/v1/meta/${ORDER}/views/form**`, (route) =>
    route.fulfill({
      json: { ...orderFormView, layout: [...orderFormView.layout.slice(0, -1), section] },
    }),
  );
  return totals.map(({ label }) => label);
}

/**
 * What of the totals somebody does not see where it belongs: a box that sticks
 * out of its place, a text that leaves the card, or one that covers another.
 */
function outsideTheCard(totals: Locator): Promise<string[]> {
  return totals.evaluate((box) => {
    const place = box.parentElement!.getBoundingClientRect();
    let card = box.parentElement!;
    while (parseFloat(getComputedStyle(card).borderLeftWidth) === 0) card = card.parentElement!;
    const edge = card.getBoundingClientRect();
    const own = box.getBoundingClientRect();
    const problems: string[] = [];
    if (own.left < place.left - 1 || own.right > place.right + 1) problems.push("the box");
    const above = box.previousElementSibling?.getBoundingClientRect();
    if (above !== undefined && above.bottom > own.top + 1) problems.push("covers what is above");
    const texts = [...box.querySelectorAll("dt, dd")].map((item) => {
      const range = document.createRange();
      range.selectNodeContents(item);
      return { name: item.textContent, at: range.getBoundingClientRect() };
    });
    if (texts.length === 0) problems.push("no totals");
    texts.forEach(({ name, at }, index) => {
      if (at.left < edge.left || at.right > edge.right) problems.push(`${name} leaves the card`);
      for (const other of texts.slice(index + 1)) {
        const apart =
          at.right <= other.at.left + 1 ||
          other.at.right <= at.left + 1 ||
          at.bottom <= other.at.top + 1 ||
          other.at.bottom <= at.top + 1;
        if (!apart) problems.push(`${name} covers ${other.name}`);
      }
    });
    return problems;
  });
}

function linesOfTheYear(date: Locator): Promise<number> {
  return date.evaluate((button) => {
    const text = document.createTreeWalker(button, NodeFilter.SHOW_TEXT);
    while (text.nextNode() !== null) {
      const at = text.currentNode.textContent?.indexOf("2026") ?? -1;
      if (at < 0) continue;
      const year = document.createRange();
      year.setStart(text.currentNode, at);
      year.setEnd(text.currentNode, at + 4);
      const rows = [...year.getClientRects()];
      const { left, right } = button.getBoundingClientRect();
      // Cut off counts as not there.
      if (rows.some((row) => row.left < left || row.right > right)) return 0;
      return new Set(rows.map((row) => row.top)).size;
    }
    return 0;
  });
}

test.describe("on a tablet", () => {
  test.use({ viewport: { width: 768, height: 1024 }, hasTouch: true });

  for (const language of ["en", "hu"]) {
    test(`large text keeps the totals in their card and the year whole (${language})`, async ({
      page,
    }) => {
      const backend = await installOrders(page, "light", { signedIn: true });
      Object.assign(backend.orders[0] ?? {}, { subtotal: "1024.90", discount_total: "12.50" });
      const labels = await installSalesTotals(page, language);
      await speak(page, language);
      await page.goto(`/app/${ORDER}/order-1`);
      const totals = page.getByRole("region", {
        name: language === "hu" ? "Összesítés" : "Totals",
      });
      await expect(totals.locator("dt")).toHaveText(labels);
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      const date = page.getByRole("button", { name: "Order date" }).first();
      // Every system has its own fonts, wider or narrower than those here.
      for (const font of FONTS) {
        const style = await page.addStyleTag({ content: `* { ${font} }` });
        expect(await outsideTheCard(totals), font).toEqual([]);
        expect(await linesOfTheYear(date), font).toBe(1);
        await style.evaluate((tag) => (tag as HTMLStyleElement).remove());
      }
    });
  }

  // "Unsaved changes" appears with the text and may move the button: only a
  // real browser shows whether the press still ends on it.
  const ON_ITS_OWN_LINE = `[aria-label="Unsaved changes"] { width: 100%; margin-bottom: 80px; }`;
  for (const press of ["click", "tap"] as const) {
    test(`one ${press} on Save from the open search is enough`, async ({ page }) => {
      const backend = await installOrders(page, "light", { signedIn: true });
      await page.goto(`/app/${ORDER}/order-1`);
      const item = page.getByLabel("Item row 1", { exact: true });
      const save = page.getByRole("button", { name: "Save" });
      await expect(item).toHaveText("Bolt M8");
      await item[press]();
      await page.keyboard.type("m8");
      await expect(page.getByRole("option")).toHaveCount(2);
      await save[press]();
      await expect(item).toHaveAccessibleDescription(/“m8” matches several records/);
      expect(backend.orders[0]?.lines).toMatchObject([{ item: "item-bolt" }, { item: "item-nut" }]);

      await page.reload();
      await page.addStyleTag({ content: ON_ITS_OWN_LINE });
      await expect(item).toHaveText("Bolt M8");
      await item[press]();
      await page.keyboard.type("nut");
      await expect(page.getByRole("option")).toHaveCount(1);
      await save[press]();
      await expect(item).toHaveText("Nut M8");
      await expect(page.getByLabel("Unsaved changes")).toHaveCount(0);
      expect(backend.orders[0]?.lines).toMatchObject([{ item: "item-nut" }, { item: "item-nut" }]);
    });
  }
});
