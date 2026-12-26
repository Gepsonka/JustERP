/**
 * Whether a browser would offer to install the app (issue #108). In its own
 * file, because it needs a full Chromium: the headless shell the other specs
 * run in does not judge installability and never reports a problem.
 */
import { expect, test } from "./hermetic.js";

test.use({ channel: "chromium" });

test("the browser accepts the manifest and its icons", async ({ page }) => {
  await page.goto("/login");
  const devtools = await page.context().newCDPSession(page);
  const { errors, data } = await devtools.send("Page.getAppManifest");
  expect(errors).toEqual([]);
  expect(JSON.parse(data ?? "{}")).toMatchObject({ name: "JustERP", display: "standalone" });
  const { installabilityErrors } = await devtools.send("Page.getInstallabilityErrors");
  // Playwright's contexts are incognito, which is the only thing in the way.
  expect(installabilityErrors.map((error) => error.errorId)).toEqual(["in-incognito"]);
});
