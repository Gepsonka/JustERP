/**
 * Print on a document and for the rows selected in a list (issue #490), fully
 * mocked backend: preview, format, PDF, ZIP, a failed print, the browser's
 * own printing, and no trace of it for people without the print right.
 */
import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import {
  stubBrandingEmpty,
  stubFeatureVerdicts,
  stubFrontendModulesEmpty,
  stubSharesDenied,
} from "./fixtures.js";
import { expect, test } from "./hermetic.js";

const ENTITY = "test.Customer";
const PRINTING = "**/api/v1/m/printing";
const FORMATS = [
  { id: "fmt-1", title: "Standard", is_default: true },
  { id: "fmt-2", title: "Short", is_default: false },
];
const FILE = "/files/print.pdf";

function json(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

interface Setup {
  pdf?: boolean;
  formats?: unknown[];
  /** Answers of the print job, the last one for good. */
  job?: { status: string; error?: string; download_url?: string }[];
}

/** The requests that asked for a print. */
async function installBackend(page: Page, setup: Setup = {}): Promise<{ sent: unknown[] }> {
  const sent: unknown[] = [];
  const answers = [...(setup.job ?? [{ status: "done", download_url: FILE }])];
  await stubAuth(page);
  await page.route("**/api/v1/me", (route) =>
    json(route, { user_id: "user-1", tenant_id: "tenant-1" }),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    json(route, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/meta/**", (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname.endsWith("/views/form")) return json(route, customerFormView);
    if (pathname.includes("/views/")) return json(route, customerListView);
    return json(route, customerMeta);
  });
  await stubFrontendModulesEmpty(page);
  await page.route("**/api/v1/resource/**", (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1);
    const record = customerRecords.find((item) => item.id === id);
    return json(route, record ?? { items: customerRecords, next_cursor: null });
  });
  await stubEmptyActivity(page);
  await stubBrandingEmpty(page);
  await stubSharesDenied(page);
  await stubFeatureVerdicts(page, [{ id: "printing.render", available: setup.pdf ?? true }]);
  await page.route(`${PRINTING}/formats/choices?**`, (route) =>
    json(route, setup.formats ?? FORMATS),
  );
  await page.route(`${PRINTING}/formats/*/preview`, (route) =>
    json(route, { html: "<h1>Acme on paper</h1>" }),
  );
  await page.route(`${PRINTING}/formats/*/html`, (route) =>
    json(route, { html: "<h1>Acme from the browser</h1>" }),
  );
  await page.route(`${PRINTING}/formats/*/render`, (route) => {
    sent.push(new URL(route.request().url()).pathname);
    return json(route, { job_id: "job-1", status: "queued" }, 202);
  });
  await page.route(`${PRINTING}/jobs/job-1`, (route) =>
    json(route, { job_id: "job-1", ...(answers.length > 1 ? answers.shift() : answers[0]) }),
  );
  await page.route(`${PRINTING}/batches/render`, (route) => {
    sent.push(route.request().postDataJSON());
    return json(route, { batch_id: "batch-1", status: "queued", total: 2, done: 0 }, 202);
  });
  await page.route(`${PRINTING}/batches/batch-1`, (route) =>
    json(route, { batch_id: "batch-1", status: "done", total: 2, done: 2, download_url: FILE }),
  );
  await page.route(`**${FILE}`, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/pdf",
      headers: { "content-disposition": 'attachment; filename="print.pdf"' },
      body: "%PDF-1.7",
    }),
  );
  return { sent };
}

async function open(page: Page, path: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/app\//);
  await page.goto(path);
}

const RECORD = `/app/${ENTITY}/rec-1`;

async function expectNoSidewaysScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

/** Check the part of the page that printing adds, not the shell around it. */
async function expectAccessible(page: Page, part: string): Promise<void> {
  // Axe runs in the page's own frame only: no script runs in the preview's.
  const { violations } = await new AxeBuilder({ page }).include(part).setLegacyMode().analyze();
  expect(
    violations.flatMap(({ id, nodes }) =>
      nodes.map((node) => `${id}: ${node.html} ${node.failureSummary}`),
    ),
  ).toEqual([]);
}

for (const { width, scheme } of [
  { width: 1280, scheme: "light" },
  { width: 375, scheme: "dark" },
] as const) {
  test.describe(`printing at ${width}px, ${scheme}`, () => {
    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height: 800 });
    });

    test("previews a document, prints it in another format and downloads it", async ({ page }) => {
      const { sent } = await installBackend(page);
      await open(page, RECORD);
      const print = page.getByRole("button", { name: "Print", exact: true });
      await print.focus();
      await page.keyboard.press("Enter");
      const dialog = page.getByRole("dialog", { name: "Print" });
      await expect(
        dialog.frameLocator("iframe").getByRole("heading", { name: "Acme on paper" }),
      ).toBeVisible();
      await dialog.getByRole("combobox", { name: "Format" }).click();
      await page.getByRole("option", { name: "Short" }).click();
      await expect(page.getByRole("listbox")).toHaveCount(0);
      await expectNoSidewaysScroll(page);
      await expectAccessible(page, "[role=dialog]");

      const [download] = await Promise.all([
        page.waitForEvent("download"),
        dialog.getByRole("button", { name: "Download PDF" }).click(),
      ]);
      expect(download.suggestedFilename()).toBe("print.pdf");
      await expect(dialog.getByText("The file is ready.")).toBeVisible();
      expect(sent).toEqual(["/api/v1/m/printing/formats/fmt-2/render"]);

      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      await expect(print).toBeFocused();
    });

    test("prints the selected rows into a ZIP", async ({ page }) => {
      const { sent } = await installBackend(page);
      await open(page, `/app/${ENTITY}`);
      await expect(
        page
          .getByRole("link", { name: /Acme/ })
          .or(page.getByRole("cell", { name: "Acme" }))
          .first(),
      ).toBeVisible();
      for (const box of await page.getByRole("checkbox", { name: /^Select (?!all)/ }).all()) {
        await box.click();
      }
      await expect(page.getByText("2 selected")).toBeVisible();
      await expectNoSidewaysScroll(page);
      await expectAccessible(page, "div:has(> [role=status] + button)");

      await page.getByRole("button", { name: "Print", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Print 2 documents" });
      await dialog.getByRole("radio", { name: /ZIP/ }).click();
      await Promise.all([
        page.waitForEvent("download"),
        dialog.getByRole("button", { name: "Download ZIP" }).click(),
      ]);
      expect(sent).toEqual([
        {
          entity: ENTITY,
          document_ids: customerRecords.map(({ id }) => id),
          mode: "zip",
          format_id: "fmt-1",
        },
      ]);
    });
  });
}

test("brings the file although the selection was cleared", async ({ page }) => {
  await installBackend(page);
  let status = "rendering";
  await page.route(`${PRINTING}/batches/batch-1`, (route) =>
    json(route, { batch_id: "batch-1", status, total: 2, done: 1, download_url: FILE }),
  );
  await open(page, `/app/${ENTITY}`);
  await page.getByRole("checkbox", { name: "Select all rows" }).click();
  await page.getByRole("button", { name: "Print", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Download PDF" }).click();
  await expect(dialog.getByText("Printing… (1/2)")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Clear", exact: true }).click();
  await expect(page.getByText("2 selected")).toHaveCount(0);

  const downloaded = page.waitForEvent("download");
  status = "done";
  await downloaded;
  await expect(page.getByText("The file is ready.")).toBeVisible();
});

test("says why a print failed and tries again", async ({ page }) => {
  await installBackend(page, {
    job: [
      { status: "failed", error: "no_file" },
      { status: "done", download_url: FILE },
    ],
  });
  await open(page, RECORD);
  await page.getByRole("button", { name: "Print", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Download PDF" }).click();
  await expect(dialog.getByRole("alert")).toContainText("could not be made or stored");
  await Promise.all([
    page.waitForEvent("download"),
    dialog.getByRole("button", { name: "Try again" }).click(),
  ]);
});

test("lets the browser print where no PDF can be made", async ({ page }) => {
  // A frame prints itself: count that instead of opening a print window.
  await page.addInitScript(() => {
    window.print = () => {
      const top = window.top as Window & { printed?: string };
      top.printed = document.body.textContent;
    };
  });
  await installBackend(page, { pdf: false });
  await open(page, RECORD);
  await page.getByRole("button", { name: "Print", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Print in the browser" }).click();
  await expect
    .poll(() => page.evaluate(() => (window as Window & { printed?: string }).printed))
    .toContain("Acme from the browser");
  // The bar for selected rows has nothing to offer then.
  await page.goto(`/app/${ENTITY}`);
  await page.getByRole("checkbox", { name: "Select all rows" }).click();
  await expect(page.getByText("2 selected")).toBeVisible();
  await expect(page.getByRole("button", { name: "Print", exact: true })).toHaveCount(0);
});

test("shows nothing of it to people who may not print", async ({ page }) => {
  await installBackend(page, { formats: [] });
  const asked = page.waitForResponse(/formats\/choices/);
  await open(page, RECORD);
  await asked;
  await expect(page.getByRole("button", { name: "Save" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Print", exact: true })).toHaveCount(0);
});
