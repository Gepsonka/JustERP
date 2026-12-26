/** Two tabs, one device (issue #108): signing out in one ends the session in both. */
import { ORDER } from "../src/test/orderFixtures.js";
import { expect, test } from "./hermetic.js";
import { installOrders, signInTo } from "./order-backend.js";

test("the next user does not see the previous user's records in another tab", async ({
  page,
  context,
}) => {
  await installOrders(page);
  await signInTo(page, `/app/${ORDER}`);
  const other = await context.newPage();
  await installOrders(other, "light", { signedIn: true });
  // Unsaved input must not hold the sign-out back either.
  await other.goto(`/app/${ORDER}/order-1`);
  await other.getByRole("textbox", { name: "Reference" }).fill("Changed");

  await page
    .getByRole("button", { name: /sign out/i })
    .first()
    .click();

  await expect(other.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  // The next user signs in there, and the server takes its time.
  await other.route(`**/api/v1/resource/${ORDER}**`, () => undefined);
  await other.getByLabel(/email/i).fill("bob@example.com");
  await other.getByLabel(/password/i).fill("secret");
  await other.getByRole("button", { name: "Sign in" }).click();
  await other.waitForURL(/\/app\//);
  await expect(other.getByRole("navigation", { name: "Primary" })).toBeVisible();
  await expect(other.locator("body")).not.toContainText("ORD-0001");
  await expect(other.locator("body")).not.toContainText("Bolt M8");
});
