import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { dirname } from "node:path";
import type { Page, Route } from "@playwright/test";
import { expect, test } from "./hermetic.js";
import { build, type BuildOptions } from "esbuild";
import { stubEmptyActivity } from "./activity-stubs.js";
import { stubFeatureVerdicts } from "./fixtures.js";
import { SHARED_SPECIFIERS } from "../scripts/shared-map.js";
import { customerListView, customerMeta } from "../src/test/fixtures.js";

const SUPABASE_USER = {
  id: "user-1",
  email: "admin@example.com",
  aud: "authenticated",
  created_at: new Date().toISOString(),
};
const SESSION = {
  access_token: "e2e-token",
  token_type: "bearer",
  expires_in: 3600,
  refresh_token: "e2e-refresh",
  user: SUPABASE_USER,
};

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
}

/** Hermetic backend: auth, session, metadata, navigation, the bundle list and files. */
async function installRuntimeBackend(page: Page, backend: RuntimeBackend): Promise<void> {
  await page.routeWebSocket("**/realtime/v1/websocket", (ws) => {
    ws.close();
  });
  await page.route("**/auth/v1/token**", async (route) => json(route, 200, SESSION));
  await page.route("**/auth/v1/user**", async (route) => json(route, 200, { user: SUPABASE_USER }));
  await page.route("**/auth/v1/logout**", async (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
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
              signature: null,
              files: [],
            },
          ]
        : [],
      signing: { required: false, key_id: null, public_key: null },
    }),
  );
  await page.route(`**${ENTRY_URL}`, async (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/javascript",
      body: Buffer.from(backend.entryBytes),
    }),
  );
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
    if (message.type() === "error" && !message.text().includes("/realtime/v1/websocket")) {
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
  const { bytes, integrity } = await buildFixture();
  await installRuntimeBackend(page, {
    entryBytes: new TextEncoder().encode("tampered!"),
    advertisedIntegrity: integrity,
    enabled: true,
  });
  await signIn(page);
  void bytes;

  // The refusal is logged with a clear reason...
  await expect
    .poll(async () => errors.filter((text) => text.includes("integrity mismatch")).length)
    .toBe(1);

  // ...the module never registers, and the shell keeps working. The menu
  // entry (backend data) may still show, but its page does not exist.
  const sidebar = page.getByRole("navigation", { name: "Primary" });
  await expect(sidebar.getByRole("link", { name: "Customers" })).toBeVisible();
  await page.goto("/xrt");
  await page.waitForTimeout(2500);
  await expect(page.getByRole("alert")).toContainText("Page not found.");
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
  await page.waitForTimeout(2500);
  await expect(page.getByRole("alert")).toContainText("Page not found.");
  const unexpected = errors.filter((text) => !text.includes("incompatible shared dependencies"));
  expect(unexpected).toEqual([]);
});
