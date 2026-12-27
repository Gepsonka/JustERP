/**
 * A right to change a record that is missing, unknown, or gone while somebody
 * works on it (issue #538).
 */
import type { Page } from "@playwright/test";
import { ORDER, orderMeta } from "../src/test/orderFixtures.js";
import { recordRights } from "../src/test/rights.js";
import { stubRecordRights } from "./fixtures.js";
import { expect, test } from "./hermetic.js";
import {
  expectAccessible,
  expectNoInputZoom,
  expectNoSideScroll,
  installOrders,
  signInTo,
  speak,
} from "./order-backend.js";

const RIGHTS = /\/api\/v1\/resource\/[^/]+\/[^/]+\/rights$/;

/** What the server says when a share is withdrawn. */
const NO_SHARE = recordRights(orderMeta, "share");

const reference = (page: Page) => page.getByRole("textbox", { name: "Reference" });

/**
 * The first save is carried out and its answer gets lost, or it never arrives.
 * Either way the right to it is gone afterwards.
 */
async function loseFirstSave(page: Page, id: string, arrives: boolean): Promise<string[]> {
  const bodies: string[] = [];
  let answer: { key: string; body: string; json: unknown } | null = null;
  await page.route(`**/api/v1/resource/${ORDER}/${id}`, async (route) => {
    const request = route.request();
    if (request.method() !== "PATCH") return route.fallback();
    const body = request.postData() ?? "";
    const key = (await request.allHeaders())["idempotency-key"] ?? "";
    bodies.push(body);
    if (bodies.length === 1) {
      if (arrives) {
        const saved = { ...(request.postDataJSON() as object), id, version: 2, docstatus: 0 };
        answer = { key, body, json: saved };
      }
      await stubRecordRights(page, NO_SHARE);
      return route.abort("connectionreset");
    }
    if (answer?.key === key) {
      if (answer.body === body) return route.fulfill({ json: answer.json });
      const errors = [{ field: "Idempotency-Key", message: "key was already used" }];
      return route.fulfill({ status: 422, json: { title: "used", errors } });
    }
    return route.fulfill({
      status: 403,
      json: { title: "Forbidden", detail: "You do not have write access to this document." },
    });
  });
  return bodies;
}

/** What the live update does: the page looks at everything again. */
async function lookAgain(page: Page): Promise<void> {
  await page.clock.fastForward(31_000);
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true })),
  );
}

for (const language of ["en", "hu"] as const) {
  const text = {
    en: {
      later: /What you changed afterwards is not saved, but it is still here/,
      discard: "Discard",
      save: "Save",
      again: "Try again",
      saved: "Saved",
      locked: "You can read this, but not change it.",
      refused: /^Not saved: You do not have write access/,
      unsaved: "Unsaved changes",
      unknown: "It is not known yet whether you can change this.",
    },
    hu: {
      later:
        "Az első próbálkozás már sikerült. Amit azóta módosított, nincs mentve, de még itt van, így kimásolhatja.",
      discard: "Elvetés",
      save: "Mentés",
      again: "Újrapróbálás",
      saved: "Mentve",
      locked: "Ezt megtekintheti, de nem módosíthatja.",
      refused: /^Nincs mentve: You do not have write access/,
      unsaved: "Nem mentett módosítások",
      unknown: "Még nem tudni, hogy módosíthatja-e.",
    },
  }[language];

  test.describe(`rights of a record, ${language}`, () => {
    test.use({ viewport: { width: 375, height: 667 }, hasTouch: true, isMobile: true });

    test("a save that went through is not called refused when the form closes", async ({
      page,
    }) => {
      await page.clock.install();
      const backend = await installOrders(page);
      await speak(page, language);
      const id = String(backend.orders[0]?.id);
      const bodies = await loseFirstSave(page, id, true);
      await signInTo(page, `/app/${ORDER}/${id}`);
      await reference(page).fill("PO-77");
      await page.getByRole("button", { name: text.save, exact: true }).tap();
      const again = page.getByRole("button", { name: text.again });
      await expect(again).toBeVisible();
      await lookAgain(page);
      await expect(page.getByText(text.locked)).toBeVisible();
      await expect(reference(page)).toHaveValue("PO-77");
      await again.tap();
      await expect(page.getByText(text.saved, { exact: true }).first()).toBeVisible();
      await expect(page.getByText(text.unsaved)).toBeHidden();
      await expect(page.getByRole("alert")).toBeHidden();
      // The same request once more, and nothing after it.
      expect(bodies).toHaveLength(2);
      expect(bodies[1]).toBe(bodies[0]);
      await expectNoSideScroll(page);
    });

    for (const heard of [true, false]) {
      const when = heard ? "the form knows" : "the form does not know yet";
      test(`text typed after a save that went through is not called saved, ${when}`, async ({
        page,
      }) => {
        await page.clock.install();
        const backend = await installOrders(page);
        await speak(page, language);
        const id = String(backend.orders[0]?.id);
        await loseFirstSave(page, id, true);
        await signInTo(page, `/app/${ORDER}/${id}`);
        await reference(page).fill("PO-77");
        await page.getByRole("button", { name: text.save, exact: true }).tap();
        await expect(page.getByRole("button", { name: text.again })).toBeVisible();
        await reference(page).fill("PO-78");
        if (heard) {
          await lookAgain(page);
          await expect(page.getByText(text.locked)).toBeVisible();
        }
        await page.getByRole("button", { name: text.again }).tap();
        await expect(page.getByText(text.later)).toBeInViewport();
        await expect(page.getByText(text.locked)).toBeVisible();
        await expect(reference(page)).toHaveValue("PO-78");
        await expectNoSideScroll(page);
        await expectAccessible(page);
        await page.getByRole("button", { name: text.discard }).tap();
        await expect(reference(page)).toHaveValue("PO-77");
        await expect(page.getByText(text.later)).toBeHidden();
      });
    }

    test("what could not be saved any more can be copied", async ({ page }) => {
      await page.clock.install();
      const backend = await installOrders(page);
      await speak(page, language);
      const id = String(backend.orders[0]?.id);
      await loseFirstSave(page, id, false);
      await signInTo(page, `/app/${ORDER}/${id}`);
      await reference(page).fill("PO-77");
      await page.getByRole("button", { name: text.save, exact: true }).tap();
      await expect(page.getByRole("button", { name: text.again })).toBeVisible();
      await lookAgain(page);
      await expect(page.getByText(text.locked)).toBeVisible();
      await page.getByRole("button", { name: text.again }).tap();
      await expect(page.getByText(text.refused)).toBeInViewport();
      await expect(reference(page)).toHaveValue("PO-77");
      await reference(page).focus();
      await reference(page).selectText();
      expect(await page.evaluate(() => getSelection()?.toString())).toBe("PO-77");
      await expectNoSideScroll(page);
      await expectAccessible(page);
      await expectNoInputZoom(page);
    });

    test("without an answer the form is closed, and says that it does not know", async ({
      page,
    }) => {
      const backend = await installOrders(page);
      await speak(page, language);
      await page.route(RIGHTS, (route) => route.fulfill({ status: 500, json: { title: "x" } }));
      await signInTo(page, `/app/${ORDER}/${String(backend.orders[0]?.id)}`);
      await expect(page.getByText(text.unknown)).toBeVisible();
      await expect(page.getByText(text.locked)).toBeHidden();
      await expect(reference(page)).not.toBeEditable();
      await expectNoSideScroll(page);
      await expectAccessible(page);
      await stubRecordRights(page);
      await page.getByRole("button", { name: text.again }).tap();
      await expect(reference(page)).toBeEditable();
      await expect(page.getByText(text.unknown)).toBeHidden();
    });
  });
}

test("a reader goes through the fields with the keyboard", async ({ page }) => {
  const backend = await installOrders(page);
  await stubRecordRights(page, NO_SHARE);
  await signInTo(page, `/app/${ORDER}/${String(backend.orders[0]?.id)}`);
  await expect(page.getByTestId("form-lock-reason")).toBeVisible();
  const fields = page.locator("main form [readonly], main [readonly]");
  const names = await fields.evaluateAll((all) => all.map((field) => field.id));
  expect(names.length).toBeGreaterThan(2);
  const reached: string[] = [];
  for (let step = 0; step < 60; step += 1) {
    await page.keyboard.press("Tab");
    reached.push(await page.evaluate(() => document.activeElement?.id ?? ""));
  }
  expect(names.filter((name) => !reached.includes(name))).toEqual([]);
  // Nothing is dimmed, or the text would be hard to read.
  const dimmed = await fields.evaluateAll(
    (all) => all.filter((field) => getComputedStyle(field).opacity !== "1").length,
  );
  expect(dimmed).toBe(0);
  await expectAccessible(page, { part: "main" });
});

test("the focus stays on the page when one's own save closes the form", async ({ page }) => {
  const backend = await installOrders(page);
  const id = String(backend.orders[0]?.id);
  await page.route(`**/api/v1/resource/${ORDER}/${id}`, async (route) => {
    if (route.request().method() === "PATCH") await stubRecordRights(page, NO_SHARE);
    return route.fallback();
  });
  await signInTo(page, `/app/${ORDER}/${id}`);
  await reference(page).fill("PO-77");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByTestId("form-lock-reason")).toBeVisible();
  await expect(page.locator("#form-document-status")).toBeFocused();
});
