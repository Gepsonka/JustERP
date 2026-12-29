/**
 * The installed app (issue #108), against a production build: development
 * has no service worker. The spec builds the app once, serves the files
 * itself and swaps them to play a deployment.
 */
import { execFile } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import type { Page } from "@playwright/test";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import { stubFrontendModulesEmpty, stubShellBoot, stubThemeMode } from "./fixtures.js";
import { expect, test } from "./hermetic.js";
import { expectAccessible } from "./order-backend.js";

const webDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const TYPES: Record<string, string> = {
  ".html": "text/html",
  ".js": "text/javascript",
  ".css": "text/css",
  ".png": "image/png",
  ".webmanifest": "application/manifest+json",
};
const NEXT_BUILD = "next-build-id";

let workDir = "";
let currentBuild = "";
let served = "";
let server: Server;
let origin = "";

/** Static files with the single-page fallback, like the production nginx. */
function serve(): Promise<void> {
  server = createServer((request, response) => {
    const path = new URL(request.url ?? "/", "http://localhost").pathname;
    const file = join(served, path);
    const found = path !== "/" && existsSync(file);
    const target = found ? file : join(served, "index.html");
    response.setHeader("Content-Type", TYPES[extname(target)] ?? "application/octet-stream");
    response.end(readFileSync(target));
  });
  const port = origin === "" ? 0 : Number(new URL(origin).port);
  return new Promise((done) => {
    server.listen(port, "127.0.0.1", () => {
      origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
      done();
    });
  });
}

async function stopServing(): Promise<void> {
  server.closeAllConnections();
  await new Promise((done) => server.close(done));
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  test.setTimeout(120_000);
  workDir = mkdtempSync(join(tmpdir(), "justerp-pwa-"));
  const first = join(workDir, "first");
  const pnpm = (...args: string[]) => promisify(execFile)("pnpm", args, { cwd: webDir });
  await pnpm("exec", "vite-node", "scripts/build-shared.ts");
  await pnpm("exec", "vite", "build", "--outDir", first, "--emptyOutDir");
  const page = readFileSync(join(first, "index.html"), "utf8");
  currentBuild = /name="justerp-build" content="([0-9a-f]+)"/.exec(page)?.[1] ?? "";
  expect(currentBuild).not.toBe("");
  // The next release: same app under another build id.
  const next = join(workDir, "next");
  cpSync(first, next, { recursive: true });
  for (const name of ["index.html", "sw.js"]) {
    const text = readFileSync(join(next, name), "utf8");
    expect(text).toContain(currentBuild);
    writeFileSync(join(next, name), text.replaceAll(currentBuild, NEXT_BUILD));
  }
});

test.beforeEach(async ({ page }) => {
  served = join(workDir, "first");
  await serve();
  await stubAuth(page);
  const json = (body: unknown) => ({ contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/v1/me", (route) =>
    route.fulfill(json({ user_id: "user-1", tenant_id: "tenant-1" })),
  );
  await page.route("**/api/v1/session/tenants", (route) =>
    route.fulfill(json([{ id: "tenant-1", name: "Acme", slug: "acme", current: true }])),
  );
  await page.route("**/api/v1/meta/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/navigation")) return route.fulfill(json({ navigation: [] }));
    if (path.endsWith("/views/list")) return route.fulfill(json(customerListView));
    if (path.endsWith("/views/form")) return route.fulfill(json(customerFormView));
    if (path.includes("/views/")) return route.fulfill({ status: 404, ...json({}) });
    return route.fulfill(json(customerMeta));
  });
  await stubFrontendModulesEmpty(page);
  await page.route("**/api/v1/resource/**", (route) =>
    route.fulfill(json({ items: customerRecords, next_cursor: null })),
  );
  await stubEmptyActivity(page);
  await stubShellBoot(page);
  await stubThemeMode(page);
});

test.afterEach(async () => {
  if (server.listening) await stopServing();
  // Each test gets a new browser context; a new port also keeps the origins apart.
  origin = "";
});

test.afterAll(() => {
  rmSync(workDir, { recursive: true, force: true });
});

/** Sign in and wait until the service worker controls the page. */
async function openApp(page: Page): Promise<void> {
  await page.goto(`${origin}/login?next=%2Fapp%2Ftest.Customer`);
  await page.getByLabel(/email/i).fill("test@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("Acme", { exact: true }).first()).toBeVisible();
  await expect
    .poll(() => page.evaluate(() => navigator.serviceWorker.controller !== null))
    .toBe(true);
}

/** Paths of everything in Cache Storage, whoever put it there. */
function cachedPaths(page: Page): Promise<string[]> {
  return page.evaluate(async () => {
    const paths: string[] = [];
    for (const name of await caches.keys()) {
      const cache = await caches.open(name);
      for (const request of await cache.keys()) paths.push(new URL(request.url).pathname);
    }
    return paths.sort();
  });
}

/** The new worker took over and dropped the old build's files. */
async function expectOnlyNextBuildStored(page: Page): Promise<void> {
  // The browser waits for the old worker to go idle, which takes seconds.
  await expect
    .poll(() => page.evaluate(() => caches.keys()), { timeout: 15_000 })
    .toEqual([`justerp-static-${NEXT_BUILD}`]);
}

function buildId(page: Page): Promise<string | null> {
  return page.locator('meta[name="justerp-build"]').getAttribute("content");
}

test("stores build files only, and nothing after signing out", async ({ page }) => {
  await openApp(page);
  // Load everything once more through the worker, records included.
  await page.reload();
  await expect(page.getByText("Globex", { exact: true }).first()).toBeVisible();

  const stored = await cachedPaths(page);
  expect(stored).toContain("/offline.html");
  expect(stored.some((path) => /^\/assets\/index-.+\.js$/.test(path))).toBe(true);
  expect(stored.filter((path) => !/^\/(assets\/.+|offline\.html)$/.test(path))).toEqual([]);

  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(page.getByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  // The offline page is the same for everybody and is only stored once.
  await expect.poll(() => cachedPaths(page)).toEqual(["/offline.html"]);
  expect(await page.evaluate(() => Object.keys(localStorage))).not.toContain("justerp-last-tenant");
  await stopServing();
  await page.reload();
  await expect(page.getByRole("heading", { name: "You are offline" })).toBeVisible();
});

test("an open page offers the new version, a fresh one simply is it", async ({ page }) => {
  await openApp(page);
  served = join(workDir, "next");

  // Coming back to the app is when it looks for a release.
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(page.getByText("A new version is available")).toBeVisible();
  await expectAccessible(page, { part: '[role="status"]' });
  expect(await buildId(page)).toBe(currentBuild);

  await page.getByRole("button", { name: "Reload", exact: true }).click();
  await expect.poll(() => buildId(page)).toBe(NEXT_BUILD);
  await expect(page.getByText("Acme", { exact: true }).first()).toBeVisible();
  await expectOnlyNextBuildStored(page);
  await expect(page.getByText("A new version is available")).toBeHidden();
});

test("a plain reload after a deployment is never the old app", async ({ page }) => {
  await openApp(page);
  served = join(workDir, "next");

  await page.reload();

  expect(await buildId(page)).toBe(NEXT_BUILD);
  await expectOnlyNextBuildStored(page);
  await expect(page.getByText("A new version is available")).toBeHidden();
});

test("without a connection it says so instead of showing stored data", async ({ page }) => {
  await openApp(page);
  await stopServing();

  await page.reload();

  await expect(page.getByRole("heading", { name: "You are offline" })).toBeVisible();
  await expect(page.locator("body")).not.toContainText("Acme");
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    await expectAccessible(page);
  }

  await serve();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("Acme", { exact: true }).first()).toBeVisible();
});

test("the retired worker switches the service worker off", async ({ page }) => {
  await openApp(page);
  served = join(workDir, "retired");
  cpSync(join(workDir, "next"), served, { recursive: true });
  cpSync(join(webDir, "scripts", "retired-sw.js"), join(served, "sw.js"));

  await page.reload();
  await expect
    .poll(
      () =>
        page.evaluate(async () => [
          (await navigator.serviceWorker.getRegistrations()).length,
          (await caches.keys()).length,
        ]),
      { timeout: 15_000 },
    )
    .toEqual([0, 0]);
  await expect(page.getByText("Acme", { exact: true }).first()).toBeVisible();
});
