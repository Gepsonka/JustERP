/**
 * Times are on the clock of the person's zone, not of their device (issue
 * #538). The device is in Kolkata here and the person in Budapest.
 */
import type { Page } from "@playwright/test";
import { ORDER, orderFormView, orderMeta } from "../src/test/orderFixtures.js";
import { expect, test } from "./hermetic.js";
import {
  expectAccessible,
  expectNoInputZoom,
  expectNoSideScroll,
  installOrders,
  signInTo,
  speak,
} from "./order-backend.js";

const SHIPPED = { name: "shipped_at", type: "datetime", label: "Shipped", in_list_view: true };

/** Orders with a point in time, and a person whose zone can be changed. */
async function installTimes(page: Page, shippedAt: string) {
  const backend = await installOrders(page);
  Object.assign(backend.orders[0] ?? {}, { shipped_at: shippedAt });
  const id = String(backend.orders[0]?.id);
  const person = { time_zone: null as string | null };
  const zones: (string | undefined)[] = [];
  await page.route("**/api/v1/session/tenants", (route) =>
    route.fulfill({
      json: [{ id: "tenant-1", name: "Acme", slug: "acme", current: true, ...person }],
    }),
  );
  await page.route("**/api/v1/profile", (route) => {
    if (route.request().method() === "PATCH") {
      const change = route.request().postDataJSON() as { time_zone?: string };
      person.time_zone = change.time_zone ?? person.time_zone;
    }
    const profile = { id: "user-1", email: "ada@test.example", display_name: "Ada" };
    const more = { user_type: "system", roles: [], language: null, default_company_id: null };
    return route.fulfill({ json: { ...profile, ...more, last_sign_in_at: null, ...person } });
  });
  await page.route(`**/api/v1/meta/**/${ORDER}`, (route) => {
    const caller_rights = { create: true, write: true, delete: true };
    return route.fulfill({
      json: { ...orderMeta, fields: [...orderMeta.fields, SHIPPED], caller_rights },
    });
  });
  await page.route(`**/api/v1/meta/**/${ORDER}/views/form`, (route) => {
    const children = [{ field: { id: "f_shipped", field: "shipped_at" } }];
    const section = { section: { id: "sec_times", label: "Times" }, children };
    return route.fulfill({
      json: { ...orderFormView, layout: [section, ...orderFormView.layout] },
    });
  });
  page.on("request", (request) => {
    if (request.url().includes("/api/v1/resource/")) zones.push(request.headers()["time-zone"]);
  });
  return { backend, id, zones };
}

const shipped = (page: Page) => page.getByLabel("Shipped", { exact: true });

for (const language of ["en", "hu"] as const) {
  const text = {
    en: {
      zone: "Time zone",
      search: /^Search/,
      saveProfile: "Save profile",
      saved: "Profile saved.",
      save: "Save",
      skipped: "The clocks go forward on this day and skip 02:30. It becomes 03:30.",
      twice: "so 02:30 comes twice. This is the one at UTC+2.",
    },
    hu: {
      zone: "Időzóna",
      search: /keres/i,
      saveProfile: "Profil mentése",
      saved: "A profil mentve.",
      save: "Mentés",
      skipped: "Ezen a napon előreállítják az órát, ezért 02:30 kimarad. Helyette 03:30 lesz.",
      twice: "ezért 02:30 kétszer is van. Ez a(z) UTC+2 szerinti.",
    },
  }[language];

  test.describe(`the time zone of a person, ${language}`, () => {
    test.use({
      viewport: { width: 375, height: 667 },
      hasTouch: true,
      isMobile: true,
      timezoneId: "Asia/Kolkata",
    });

    test("the profile's zone replaces the device's, on forms and lists", async ({ page }) => {
      const { id, zones } = await installTimes(page, "2026-07-01T20:30:00+00:00");
      await speak(page, language);
      await signInTo(page, `/app/${ORDER}/${id}`);
      await expect(shipped(page)).toHaveValue("2026-07-02T02:00");
      expect(zones.at(-1)).toMatch(/^Asia\/(Kolkata|Calcutta)$/); // browsers differ

      await page.goto("/app/profile");
      await page.getByRole("combobox", { name: text.zone }).tap();
      await page.getByRole("combobox", { name: text.search }).fill("budapest");
      await page.getByRole("option", { name: "Europe/Budapest" }).tap();
      await expectNoSideScroll(page);
      await expectAccessible(page);
      await expectNoInputZoom(page);
      await page.getByRole("button", { name: text.saveProfile }).tap();
      await expect(page.getByText(text.saved)).toBeVisible();

      await page.goto(`/app/${ORDER}/${id}`);
      await expect(shipped(page)).toHaveValue("2026-07-01T22:30");
      await page.setViewportSize({ width: 1280, height: 800 }); // a phone shows fewer columns
      await page.goto(`/app/${ORDER}`);
      await expect(page.getByText(/22[:.]30|10:30\sPM/).first()).toBeVisible();
    });

    test("the hours of a clock change are explained, and stored as shown", async ({ page }) => {
      const { backend, id } = await installTimes(page, "2026-07-01T20:30:00+00:00");
      await page.route("**/api/v1/session/tenants", (route) =>
        route.fulfill({
          json: [
            {
              id: "tenant-1",
              name: "Acme",
              slug: "acme",
              current: true,
              time_zone: "Europe/Budapest",
            },
          ],
        }),
      );
      await speak(page, language);
      await signInTo(page, `/app/${ORDER}/${id}`);
      const save = page.getByRole("button", { name: text.save, exact: true });

      await shipped(page).fill("2026-03-29T02:30");
      await expect(page.getByText(text.skipped)).toBeVisible();
      await expectNoSideScroll(page);
      await save.tap();
      await expect(shipped(page)).toHaveValue("2026-03-29T03:30");
      await expect
        .poll(() => Date.parse(String(backend.orders[0]?.shipped_at)))
        .toBe(Date.UTC(2026, 2, 29, 1, 30));

      await shipped(page).fill("2026-10-25T02:30");
      await expect(page.getByText(text.twice)).toBeVisible();
      await expectNoSideScroll(page);
      await expectAccessible(page);
      await save.tap();
      await expect
        .poll(() => Date.parse(String(backend.orders[0]?.shipped_at)))
        .toBe(Date.UTC(2026, 9, 25, 0, 30));
    });
  });
}

test.describe("typing on the keys, with the device in another zone", () => {
  test.use({ timezoneId: "Asia/Kolkata", locale: "en-US" });

  const open = async (page: Page, shippedAt: string) => {
    const { backend, id } = await installTimes(page, shippedAt);
    await page.route("**/api/v1/session/tenants", (route) =>
      route.fulfill({
        json: [
          {
            id: "tenant-1",
            name: "Acme",
            slug: "acme",
            current: true,
            time_zone: "Europe/Budapest",
          },
        ],
      }),
    );
    await signInTo(page, `/app/${ORDER}/${id}`);
    return () => Date.parse(String(backend.orders[0]?.shipped_at));
  };
  /** The first three parts are the date, in the order of the browser; then hour and minute. */
  const goTo = async (page: Page, part: number) => {
    await shipped(page).focus();
    // Focusing a field that has the focus leaves the keys where they were.
    for (let index = 0; index < 6; index += 1) await page.keyboard.press("ArrowLeft");
    for (let index = 0; index < part; index += 1) await page.keyboard.press("ArrowRight");
  };

  test("a year typed again arrives as it was typed", async ({ page }) => {
    const stored = await open(page, "2026-03-15T13:30:00+00:00");
    await expect(shipped(page)).toHaveValue("2026-03-15T14:30");
    for (let part = 0; part < 3; part += 1) {
      await goTo(page, part);
      await page.keyboard.press("ArrowUp");
      const isYear = (await shipped(page).inputValue()).startsWith("2027");
      await page.keyboard.press("ArrowDown");
      if (isYear) break;
    }
    await expect(shipped(page)).toHaveValue("2026-03-15T14:30");
    await page.keyboard.type("2027", { delay: 50 });
    await expect(shipped(page)).toHaveValue("2027-03-15T14:30");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(stored).toBe(Date.UTC(2027, 2, 15, 13, 30));
  });

  test("the hour typed again stays in the second of a doubled hour", async ({ page }) => {
    const stored = await open(page, "2026-10-25T01:30:00+00:00");
    await expect(shipped(page)).toHaveValue("2026-10-25T02:30");
    await goTo(page, 3);
    await page.keyboard.type("02", { delay: 50 });
    await expect(shipped(page)).toHaveValue("2026-10-25T02:30");
    // The minutes after it, so that there is something to save.
    await goTo(page, 4);
    await page.keyboard.type("45", { delay: 50 });
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(stored).toBe(Date.UTC(2026, 9, 25, 1, 45));
  });

  test("minutes typed again stay in the second of a doubled hour", async ({ page }) => {
    const stored = await open(page, "2026-10-25T01:30:00+00:00");
    await expect(shipped(page)).toHaveValue("2026-10-25T02:30");
    await goTo(page, 4);
    await page.keyboard.press("Backspace");
    await expect(shipped(page)).toHaveValue("");
    await page.keyboard.type("50");
    await expect(shipped(page)).toHaveValue("2026-10-25T02:50");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(stored).toBe(Date.UTC(2026, 9, 25, 1, 50));
  });
});
