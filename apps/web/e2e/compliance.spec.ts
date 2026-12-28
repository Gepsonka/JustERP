import type { Page, Route } from "@playwright/test";
import { stubAuth } from "./auth-stubs.js";
import { stubBrandingEmpty, stubFeatureVerdicts, stubFrontendModulesEmpty } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

/**
 * The export page in the built app (issue #468): every compliance request
 * carries the session's token, and the presigned storage link never does.
 */
const EXPORTS = "/api/v1/m/compliance/exports";
const STORAGE = "https://storage.example.test";

function json(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

function job(id: string, kind: "full" | "subject") {
  return { id, kind, status: "done", done_entities: 1, total_entities: 1 };
}

async function installBackend(page: Page): Promise<{ refused: string[]; storage: string[] }> {
  const refused: string[] = [];
  const storage: string[] = [];
  const jobs = [job("job-subject", "subject")];

  await stubAuth(page, { signedIn: true });
  await page.route("**/api/v1/me", (route) =>
    json(route, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", (route) => json(route, { mode: "light" }));
  await stubFrontendModulesEmpty(page);
  await page.route("**/api/v1/meta/navigation", (route) =>
    json(route, {
      navigation: [
        { section: "Administration", label: "Data exports", path: "/compliance/exports" },
      ],
      enabled_modules: ["compliance"],
    }),
  );
  await stubFeatureVerdicts(page);
  await stubBrandingEmpty(page);
  await page.route("**/api/v1/notifications/**", (route) => json(route, { count: 0 }));

  // Like the server: no token, no answer.
  await page.route("**/api/v1/m/compliance/**", async (route) => {
    const request = route.request();
    const call = `${request.method()} ${new URL(request.url()).pathname}`;
    if (!(await request.headerValue("authorization"))?.startsWith("Bearer ")) {
      refused.push(call);
      return json(route, { detail: "Missing bearer token" }, 401);
    }
    if (call === `GET ${EXPORTS}`) return json(route, jobs);
    if (call === `POST ${EXPORTS}`) return json(route, job("job-full", "full"), 201);
    if (call === `POST ${EXPORTS}/job-full/run`) {
      jobs.unshift(job("job-full", "full"));
      return json(route, jobs[0]);
    }
    if (call === `GET ${EXPORTS}/job-full/download`) {
      return json(route, { url: `${STORAGE}/export.zip?signature=x`, expires_in: 900 });
    }
    if (call === `GET ${EXPORTS}/job-subject/download`) {
      return route.fulfill({
        contentType: "application/json",
        headers: { "content-disposition": 'attachment; filename="subject.json"' },
        body: "{}",
      });
    }
    return json(route, { detail: `not stubbed: ${call}` }, 404);
  });
  // A download started by a link skips `page.route` in some engines; the
  // context sees it, with the headers it was sent.
  await page.context().route(`${STORAGE}/**`, async (route) => {
    storage.push((await route.request().headerValue("authorization")) ?? "no token");
    await route.fulfill({
      contentType: "application/zip",
      headers: { "content-disposition": 'attachment; filename="export.zip"' },
      body: "zip",
    });
  });
  return { refused, storage };
}

test("exports the tenant's data and downloads both kinds of file", async ({ page }) => {
  const { refused, storage } = await installBackend(page);
  await page.goto("/compliance/exports");
  const rows = page.getByRole("main").getByRole("listitem");
  await expect(rows).toHaveCount(1);

  const subject = page.waitForEvent("download");
  await rows.getByRole("button", { name: "Download" }).click();
  expect((await subject).suggestedFilename()).toBe("subject.json");

  await page.getByRole("button", { name: "New full export" }).click();
  await expect(rows).toHaveCount(2);
  const full = page.waitForEvent("download");
  await rows.first().getByRole("button", { name: "Download" }).click();
  expect((await full).suggestedFilename()).toBe("export.zip");

  expect(storage).toEqual(["no token"]);
  expect(refused).toEqual([]);
});
