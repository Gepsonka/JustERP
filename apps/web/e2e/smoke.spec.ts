import { expect, test } from "@playwright/test";

/** Signed-out visitors land on the login page (see `e2e/crud.spec.ts` for flows). */
test("signed-out root redirects to login", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
});
