import { createHash, generateKeyPairSync, sign } from "node:crypto";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import type { Page, Route } from "@playwright/test";
import { build, type BuildOptions } from "esbuild";
import { SHARED_SPECIFIERS } from "../scripts/shared-map.js";
import { customerListView, customerMeta } from "../src/test/fixtures.js";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubAuth } from "./auth-stubs.js";
import { stubFeatureVerdicts } from "./fixtures.js";
import { expect, test } from "./hermetic.js";

/** Scratch runtime module: built in the test, like a published bundle. */
const FIXTURE_SOURCE = `
import { defineFrontendModule } from "@justerp/engine";

function XrtPage() {
  return <h1>XRT board</h1>;
}

export default defineFrontendModule({
  name: "xrt",
  routes: [{ path: "/xrt", component: XrtPage }],
  navigation: [{ section: "Extras", label: "XRT board", path: "/xrt" }],
});
`;

const thisDir = dirname(fileURLToPath(import.meta.url));
const webDir = dirname(thisDir);

const ENTRY_URL = "/api/v1/frontend-modules/xrt/0.1.0/index.js";

/** The deployment's signing key: the list is signed as the hosted service signs it. */
const signingKey = generateKeyPairSync("ed25519");

function sha384Sri(data: Uint8Array): string {
  return `sha384-${createHash("sha384").update(data).digest("base64")}`;
}

/** Bundle the fixture the way `build:bundle` does: single ESM file, shared external. */
async function buildFixture(): Promise<{ bytes: Uint8Array; integrity: string }> {
  const result = await build({
    stdin: { contents: FIXTURE_SOURCE, resolveDir: webDir, loader: "tsx" },
    bundle: true,
    format: "esm",
    platform: "browser",
    write: false,
    jsx: "automatic",
    external: [...SHARED_SPECIFIERS],
    logLevel: "silent",
  } satisfies BuildOptions);
  const text = result.outputFiles[0]?.text ?? "";
  const bytes = new TextEncoder().encode(text);
  return { bytes, integrity: sha384Sri(bytes) };
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

interface RuntimeBackend {
  /** Bundle bytes served at the entry URL (tampered variants differ). */
  entryBytes: Uint8Array;
  /** Integrity advertised by the tenant list (mismatch => tampered). */
  advertisedIntegrity: string;
  /** Shared versions advertised (major mismatch => refused). */
  advertisedShared?: Record<string, string>;
  /** Whether the tenant list and navigation include the module. */
  enabled: boolean;
  /** The bundle is not answered before this settles. */
  entryGate?: Promise<void>;
}

/** Hermetic backend: auth, session, metadata, navigation, the bundle list and files. */
async function installRuntimeBackend(page: Page, backend: RuntimeBackend): Promise<void> {
  await stubAuth(page);
  await page.route("**/api/v1/me", async (route) =>
    json(route, 200, { user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
  );
  await page.route("**/api/v1/session/tenants", async (route) =>
    json(route, 200, [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }]),
  );
  await page.route("**/api/v1/shares**", async (route) => json(route, 200, []));
  await page.route("**/api/v1/meta/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/views/form")) return json(route, 200, customerListView);
    if (url.pathname.endsWith("/views/list")) return json(route, 200, customerListView);
    return json(route, 200, customerMeta);
  });
  await page.route("**/api/v1/resource/**", async (route) =>
    json(route, 200, { items: [], next_cursor: null }),
  );
  // Registered after the catch-all above, so it wins for its own path.
  await page.route("**/api/v1/meta/navigation", async (route) => {
    const navigation = [{ section: "Sales", label: "Customers", path: "/app/crm.Customer" }];
    if (backend.enabled) {
      navigation.push({ section: "Extras", label: "XRT board", path: "/xrt" });
    }
    return json(route, 200, { navigation });
  });
  const signature = sign(null, backend.entryBytes, signingKey.privateKey).toString("base64");
  await page.route("**/api/v1/meta/frontend-modules", async (route) =>
    json(route, 200, {
      modules: backend.enabled
        ? [
            {
              module: "xrt",
              version: "0.1.0",
              entry: ENTRY_URL,
              integrity: backend.advertisedIntegrity,
              shared: backend.advertisedShared ?? { react: "19.0.0" },
              depends: [],
              signature: { key_id: "e2e", value: signature },
              files: [],
              pages: ["/xrt"],
            },
          ]
        : [],
      signing: {
        required: true,
        key_id: "e2e",
        public_key: signingKey.publicKey.export({ format: "jwk" }),
      },
    }),
  );
  await page.route(`**${ENTRY_URL}`, async (route) => {
    await backend.entryGate;
    await route.fulfill({
      status: 200,
      contentType: "text/javascript",
      body: Buffer.from(backend.entryBytes),
    });
  });
  await stubFeatureVerdicts(page);
  await stubEmptyActivity(page);
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel(/email/i).fill("admin@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
  await page.waitForURL(/\/app\//);
}

function collectConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") {
      errors.push(message.text());
    }
  });
  return errors;
}

test("a published frontend module installs without rebuilding the app", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = collectConsoleErrors(page);
  const { bytes, integrity } = await buildFixture();
  await installRuntimeBackend(page, {
    entryBytes: bytes,
    advertisedIntegrity: integrity,
    enabled: true,
  });
  await signIn(page);

  // The runtime module's navigation entry appears without a rebuild...
  const sidebar = page.getByRole("navigation", { name: "Primary" });
  await expect(sidebar.getByRole("link", { name: "Extras" })).toBeVisible();

  // ...and its page renders.
  await sidebar.getByRole("link", { name: "Extras" }).click();
  await expect(page.getByRole("heading", { name: "XRT board" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("disabling a runtime module for the tenant hides it", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = collectConsoleErrors(page);
  const { bytes, integrity } = await buildFixture();
  const backend: RuntimeBackend = {
    entryBytes: bytes,
    advertisedIntegrity: integrity,
    enabled: true,
  };
  await installRuntimeBackend(page, backend);
  await signIn(page);

  const sidebar = page.getByRole("navigation", { name: "Primary" });
  await expect(sidebar.getByRole("link", { name: "Extras" })).toBeVisible();

  // Disable for the tenant: the list and the menu drop the module, and a
  // reload unmounts its page (the `*` route takes over).
  backend.enabled = false;
  await page.reload();
  await expect(page.getByRole("heading", { name: "Customer" })).toBeVisible();
  await expect(sidebar.getByRole("link", { name: "Extras" })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("a tampered bundle is refused and logged without breaking the shell", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = collectConsoleErrors(page);
  const { integrity } = await buildFixture();
  await installRuntimeBackend(page, {
    entryBytes: new TextEncoder().encode("tampered!"),
    advertisedIntegrity: integrity,
    enabled: true,
  });
  await signIn(page);

  // The refusal is logged with a clear reason...
  await expect
    .poll(async () => errors.filter((text) => text.includes("integrity mismatch")).length)
    .toBe(1);

  // ...the module never registers, and the shell keeps working. The menu
  // entry (backend data) still shows, and its page says why it is empty.
  const sidebar = page.getByRole("navigation", { name: "Primary" });
  await expect(sidebar.getByRole("link", { name: "Customers" })).toBeVisible();
  await page.goto("/xrt");
  await expect(page.getByRole("alert")).toContainText("This module failed to load.");
  await expect(page.getByRole("alert")).toContainText("Module xrt was disabled");
  const unexpected = errors.filter((text) => !text.includes("integrity mismatch"));
  expect(unexpected).toEqual([]);
});

test("a bundle built against incompatible shared dependencies is refused", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = collectConsoleErrors(page);
  const { bytes, integrity } = await buildFixture();
  await installRuntimeBackend(page, {
    entryBytes: bytes,
    advertisedIntegrity: integrity,
    advertisedShared: { react: "18.0.0" },
    enabled: true,
  });
  await signIn(page);

  await expect
    .poll(
      async () => errors.filter((text) => text.includes("incompatible shared dependencies")).length,
    )
    .toBe(1);
  const sidebar = page.getByRole("navigation", { name: "Primary" });
  await expect(sidebar.getByRole("link", { name: "Customers" })).toBeVisible();
  await page.goto("/xrt");
  await expect(page.getByRole("alert")).toContainText("This module failed to load.");
  await expect(page.getByRole("alert")).toContainText("Module xrt was disabled");
  const unexpected = errors.filter((text) => !text.includes("incompatible shared dependencies"));
  expect(unexpected).toEqual([]);
});

/** A backend whose bundle stays on its way until `arrive` is called. */
async function heldBack(page: Page): Promise<() => void> {
  const { bytes, integrity } = await buildFixture();
  let arrive = (): void => undefined;
  const entryGate = new Promise<void>((resolve) => {
    arrive = resolve;
  });
  await installRuntimeBackend(page, {
    entryBytes: bytes,
    advertisedIntegrity: integrity,
    enabled: true,
    entryGate,
  });
  return arrive;
}

test("a link to the page and a reload of it wait for the module", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = collectConsoleErrors(page);
  const arrive = await heldBack(page);

  // Followed while signed out: sign-in leads back to the page that was asked for.
  await page.goto("/xrt");
  await page.getByLabel(/email/i).fill("admin@example.com");
  await page.getByLabel(/password/i).fill("secret");
  await page.getByRole("button", { name: "Sign in" }).click();

  const board = page.getByRole("heading", { name: "XRT board" });
  await expect(page.getByRole("status").filter({ hasText: "Loading page…" })).toBeVisible();
  await expect(page.getByText("Page not found.")).toHaveCount(0);
  arrive();
  await expect(board).toBeVisible();

  await page.reload();
  await expect(board).toBeVisible();
  await expect(page.getByText("Page not found.")).toHaveCount(0);
  await expect(page).toHaveURL(/\/xrt$/);
  expect(errors).toEqual([]);
});

test("a path no module has is not found once the modules are in", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const arrive = await heldBack(page);
  await signIn(page);

  await page.goto("/nothing-here");
  await expect(page.getByRole("status").filter({ hasText: "Loading page…" })).toBeVisible();
  await expect(page.getByText("Page not found.")).toHaveCount(0);
  arrive();
  await expect(page.getByRole("alert")).toContainText("Page not found.");
});

test("a module switched on in the Apps page works without a reload", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = collectConsoleErrors(page);
  const { bytes, integrity } = await buildFixture();
  const backend: RuntimeBackend = {
    entryBytes: bytes,
    advertisedIntegrity: integrity,
    enabled: false,
  };
  await installRuntimeBackend(page, backend);
  const module = {
    name: "xrt",
    title: "XRT",
    application: true,
    category: "Extras",
    summary: "A scratch module",
    icon: null,
    installed: true,
    dependents: [],
    unmet_uses: [],
    description: null,
    author: null,
    website: null,
    version: "0.1.0",
    depends: [],
    auto_install: false,
    demo: [],
    provides_entities: [],
    provides_roles: [],
    provides_features: [],
    uses: [],
  };
  await page.route("**/api/v1/modules/xrt**", async (route) => {
    if (route.request().method() === "GET") {
      return json(route, 200, { ...module, enabled: backend.enabled });
    }
    const body = route.request().postDataJSON() as { preview?: boolean };
    const applied = body.preview !== true;
    if (applied) backend.enabled = true;
    return json(route, 200, {
      requested: "xrt",
      to_enable: ["xrt"],
      already_enabled: [],
      applied,
    });
  });
  await signIn(page);

  await page.goto("/apps/xrt");
  const sidebar = page.getByRole("navigation", { name: "Primary" });
  await expect(sidebar.getByRole("link", { name: "Extras" })).toHaveCount(0);
  await page.evaluate(() => Object.assign(window, { sameDocument: true }));
  await page.getByRole("button", { name: "Enable", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Enable", exact: true }).click();

  await sidebar.getByRole("link", { name: "Extras" }).click();
  await expect(page.getByRole("heading", { name: "XRT board" })).toBeVisible();
  expect(await page.evaluate(() => "sameDocument" in window)).toBe(true);
  expect(errors).toEqual([]);
});
