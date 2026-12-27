/** Signing out while the sign-in service is away (issue #521), as on a shared computer. */
import { ORDER } from "../src/test/orderFixtures.js";
import { expect, test } from "./hermetic.js";
import { installOrders, signInTo } from "./order-backend.js";

for (const width of [1280, 375]) {
  test(`leaves nobody signed in after a reload, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 812 });
    await installOrders(page);
    await signInTo(page, `/app/${ORDER}`);
    let away = true;
    // Until it is back, the service still knows the session: the cookie would work.
    await page.route("**/auth/sign-out**", (route) => (away ? route.abort() : route.fallback()));

    if (width < 768) await page.getByRole("button", { name: "Open header menu" }).click();
    await page
      .getByRole("button", { name: /sign out/i })
      .filter({ visible: true })
      .first()
      .click();
    const heading = page.getByRole("heading", { name: "Sign in to JustERP" });
    await expect(heading).toBeVisible();
    await expect(page.locator("body")).not.toContainText("ORD-0001");

    await page.goto(`/app/${ORDER}`);
    await expect(heading).toBeVisible();
    await expect(page.getByText("Your session on the server has not ended yet")).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);

    away = false;
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(page.getByText("Your session on the server has ended too.")).toBeVisible();
  });
}
