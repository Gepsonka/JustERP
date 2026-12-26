/**
 * One full flow on a phone (issue #108): sign in, find a document in a
 * filtered card list, edit a child row, save, approve. Runs with a touch
 * screen, in light and dark, with an accessibility check on every screen.
 */
import { ORDER } from "../src/test/orderFixtures.js";
import { expect, test } from "./hermetic.js";
import {
  expectAccessible,
  expectNoInputZoom,
  expectNoSideScroll,
  expectTouchTargets,
  installOrders,
  signInTo,
} from "./order-backend.js";

test.use({ viewport: { width: 375, height: 667 }, hasTouch: true, isMobile: true });

for (const scheme of ["light", "dark"] as const) {
  test(`find, edit, save and approve an order on a phone (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    const backend = await installOrders(page, scheme);

    await page.goto(`/login?next=${encodeURIComponent(`/app/${ORDER}`)}`);
    await expectNoSideScroll(page);
    await page.getByLabel(/email/i).fill("test@example.com");
    await page.getByLabel(/password/i).fill("secret");
    await page.getByRole("button", { name: "Sign in" }).tap();

    // List: cards, folded filters.
    await expect(page.getByRole("link", { name: /ORD-0002/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /ORD-0001/ })).toContainText("Bolt M8");
    await expectNoSideScroll(page);
    await expectTouchTargets(page);
    await expectAccessible(page);
    await page.getByRole("button", { name: "Filters" }).tap();
    await expectAccessible(page);
    await page.getByRole("combobox", { name: "Status" }).tap();
    await page.getByRole("option", { name: "Draft" }).tap();
    await expect.poll(() => backend.filters.at(-1)).toContain("Draft");
    await expect(page.getByRole("link", { name: /ORD-0001/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /ORD-0002/ })).toBeHidden();

    // Form: Save is in reach without scrolling, whatever the scroll position.
    await page.getByRole("link", { name: /ORD-0001/ }).tap();
    const actions = page.getByRole("group", { name: "Form actions" });
    const save = actions.getByRole("button", { name: "Save" });
    await expect(save).toBeInViewport({ ratio: 1 });
    await expect(actions).toContainText("$1,026.90");
    await expectNoInputZoom(page);
    await expectNoSideScroll(page);
    await expectTouchTargets(page);
    await expectAccessible(page);

    // Child row: search the linked item and change the quantity in the sheet.
    await page.getByRole("button", { name: /Edit row 1/ }).tap();
    const sheet = page.getByRole("dialog", { name: "Lines: row 1 of 2" });
    await expect(sheet).toBeVisible();
    await expectAccessible(page);
    await sheet.getByRole("combobox", { name: /Item/ }).tap();
    const picker = page.getByRole("dialog", { name: "Item" });
    await expect(picker).toBeVisible();
    await expectAccessible(page);
    await picker.getByPlaceholder("Search…").fill("nut");
    await picker.getByRole("option", { name: /Nut M8/ }).tap();
    await expect(sheet.getByRole("combobox", { name: /Item/ })).toContainText("Nut M8");
    await sheet.getByRole("textbox", { name: /Quantity/ }).fill("6");
    await sheet.getByRole("button", { name: "Done" }).tap();
    await expect(page.getByRole("button", { name: /Edit row 1/ })).toContainText("Quantity 6");
    await expect(page.getByText("Totals update when you save.")).toBeVisible();

    await save.tap();
    await expect(actions).toContainText("$16.00");
    await expect(page.getByText("Totals update when you save.")).toBeHidden();
    expect(backend.orders[0]?.lines).toMatchObject([
      { id: "line-1", item: "item-nut", qty: "6" },
      { id: "line-2" },
    ]);

    // Workflow action with a comment, from the same bar.
    await actions.getByRole("button", { name: "Approve" }).tap();
    const dialog = page.getByRole("dialog", { name: "Approve" });
    await expect(dialog).toBeVisible();
    await expectAccessible(page);
    await dialog.getByLabel("Comment").fill("Fine by me");
    await dialog.getByRole("button", { name: "Confirm" }).tap();
    await expect(page.getByTitle("Status: Approved")).toBeVisible();
    expect(backend.comments).toEqual(["Fine by me"]);
  });
}

test("the action bar leaves the last field and the drawer its last entry reachable", async ({
  page,
}) => {
  await installOrders(page, "light");
  await signInTo(page, `/app/${ORDER}/order-1`);

  // Scrolled to the end, the bar sits below the content instead of on it.
  const bar = page.getByRole("group", { name: "Form actions" });
  await expect(bar).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  const comment = page.getByRole("complementary", { name: "Activity" });
  const [barBox, lastBox] = [await bar.boundingBox(), await comment.boundingBox()];
  expect(lastBox!.y + lastBox!.height).toBeLessThanOrEqual(barBox!.y);

  // Jumping to a field (keyboard, "next" on the phone's keyboard) stops
  // clear of the bars at both ends.
  const total = page.getByRole("textbox", { name: "Grand total" });
  await page.evaluate(() => window.scrollTo(0, 0));
  await total.evaluate((field) => field.scrollIntoView({ block: "nearest" }));
  const totalBox = await total.boundingBox();
  expect(totalBox!.y + totalBox!.height).toBeLessThanOrEqual((await bar.boundingBox())!.y);
  const reference = page.getByRole("textbox", { name: "Reference" });
  await reference.evaluate((field) => field.scrollIntoView({ block: "nearest" }));
  const headerBox = await page.getByRole("banner").boundingBox();
  expect((await reference.boundingBox())!.y).toBeGreaterThanOrEqual(
    headerBox!.y + headerBox!.height,
  );

  // The drawer scrolls, so signing out works on short screens too.
  await page.setViewportSize({ width: 375, height: 480 });
  await page.getByRole("button", { name: "Open header menu" }).tap();
  // The rule also counts the initials and the shortcut, which are decoration
  // hidden from assistive tech; the names contain the actual words.
  await expectAccessible(page, { except: ["label-content-name-mismatch"] });
  await page.getByRole("dialog").getByRole("button", { name: "Sign out" }).tap();
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
});
