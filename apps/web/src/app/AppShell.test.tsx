import { deviceTimeZone, frontendRegistry, postOnce, timeZone } from "@justerp/engine";
import { clearLinkLabelCache } from "@justerp/ui";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { AppRoutes } from "../App.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { AuthProvider } from "./auth.js";
import { sessionTenantsKey } from "./useTenantMemberships.js";

const ENTITY = "test.Customer";
let sidecar = new FakeAuthSidecar({ signedIn: true });

vi.mock("@justerp/ui", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@justerp/ui")>();
  return { ...mod, clearLinkLabelCache: vi.fn() };
});

function useShellBackend() {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      listView: customerListView,
      records: customerRecords,
      navigation: [
        { section: "Sales", label: "Customers", path: "/app/test.Customer", icon: "Users" },
      ],
    }),
  );
}

beforeEach(() => {
  sidecar = new FakeAuthSidecar({ signedIn: true });
  server.use(...sidecar.handlers());
  vi.mocked(clearLinkLabelCache).mockClear();
});

function renderShell(route: string, queryClient = testQueryClient()): void {
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
    </AuthProvider>,
    { route, queryClient },
  );
}

describe("AppShell", () => {
  it("renders endpoint navigation, tenant switcher and sign-out", async () => {
    useShellBackend();
    renderShell("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    expect(screen.getByRole("navigation", { name: "Primary" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Customers" })).toHaveAttribute(
      "href",
      "/app/test.Customer",
    );
    // The entry's `icon` name resolves through the shared `Icon` component.
    expect(screen.getByRole("link", { name: "Customers" }).querySelector("svg")).not.toBeNull();
    expect(screen.getByLabelText("Active company")).toHaveTextContent("tenant-1");
    expect(screen.getByRole("button", { name: /sign out/i })).toBeVisible();
  });

  it("opens the record of a module's write whose answer is no longer kept", async () => {
    useShellBackend();
    const [record] = customerRecords;
    const details = { records: [{ entity: ENTITY, id: record?.id }] };
    server.use(
      http.post("/api/v1/m/test/make", () =>
        HttpResponse.json({ title: "Already done", details }, { status: 410 }),
      ),
    );
    renderShell("/app/test.Customer");
    await screen.findByRole("heading", { name: "Customer" });
    await expect(postOnce("/api/v1/m/test/make", {})).rejects.toThrow(/saved at the first attempt/);
    // The list has a filter of that name.
    await waitFor(() =>
      expect(screen.getByLabelText(/Customer name/)).toHaveValue(String(record?.customer_name)),
    );
    expect(await screen.findByText(/^This was saved at the first attempt/)).toBeInTheDocument();
  });

  it("still applies the tenant theme when the memberships request fails", async () => {
    // A failed /session/tenants must not silence theming for the whole
    // page life: it resolves to the tenant scope instead of "unknown".
    useShellBackend();
    window.localStorage.clear();
    document.getElementById("justerp-tenant-theme")?.remove();
    server.use(
      http.get("/api/v1/session/tenants", () => new HttpResponse(null, { status: 500 })),
      http.get("/api/v1/meta/theme/mode", () => HttpResponse.json({ mode: "system" })),
      http.get("/api/v1/meta/theme", () =>
        HttpResponse.json({
          id: "acme",
          name: "Acme",
          override: { extends: "justerp" },
          css: ":root { --tenant-fallback: 1; }",
          etag: '"shell-v1"',
        }),
      ),
      http.get("/api/v1/meta/branding", () => HttpResponse.json({ logo: null, favicon: null })),
    );
    renderShell("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    await waitFor(() =>
      expect(document.getElementById("justerp-tenant-theme")?.textContent).toContain(
        "--tenant-fallback",
      ),
    );
    expect(document.documentElement.dataset.brand).toBe("acme");
  });

  it("shows times in the zone of the membership, and in the device's without one", async () => {
    useShellBackend();
    let zone: string | null = "Asia/Kolkata";
    server.use(
      http.get("/api/v1/session/tenants", () =>
        HttpResponse.json([
          { id: "tenant-1", name: "Acme", slug: "acme", current: true, time_zone: zone },
        ]),
      ),
    );
    const queryClient = testQueryClient();
    renderShell("/app/test.Customer", queryClient);
    await waitFor(() => expect(timeZone()).toBe("Asia/Kolkata"));
    zone = null;
    await act(() => queryClient.invalidateQueries({ queryKey: sessionTenantsKey }));
    await waitFor(() => expect(timeZone()).toBe(deviceTimeZone()));
  });

  it("opens the command palette with Cmd+K", async () => {
    useShellBackend();
    renderShell("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    fireEvent.keyDown(window, { key: "k", metaKey: true });
    expect(await screen.findByRole("dialog", { name: "Command palette" })).toBeVisible();
  });

  it("navigates from the sheet on a 375px viewport and closes it", async () => {
    // The rail collapses into a left Sheet below md (CSS); the sheet itself
    // is state-driven, so this proves the 375px navigation path end to end.
    window.innerWidth = 375;
    window.dispatchEvent(new Event("resize"));
    try {
      useShellBackend();
      renderShell("/app/test.Customer/new");

      expect(await screen.findByRole("heading", { name: "New Customer" })).toBeVisible();
      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: "Open header menu" }));
      const menu = await screen.findByRole("dialog", { name: "Header menu" });
      expect(menu).toBeVisible();
      // The sheet carries the same rail content as the desktop sidebar.
      await user.click(within(menu).getByRole("link", { name: "Customers" }));
      expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
      expect(screen.queryByRole("dialog", { name: "Header menu" })).toBeNull();
    } finally {
      window.innerWidth = 1024;
      window.dispatchEvent(new Event("resize"));
    }
  });

  it("opens the header menu and signs out from it", async () => {
    const user = userEvent.setup();
    useShellBackend();
    renderShell("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    // The small-screen menu starts closed; its actions are unreachable until opened.
    expect(screen.queryByLabelText("Header menu")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Open header menu" }));
    expect(await screen.findByLabelText("Header menu")).toBeVisible();
    const signOuts = screen.getAllByRole("button", { name: /sign out/i });
    const menuSignOut = signOuts.at(-1);
    expect(menuSignOut).toBeDefined();
    if (menuSignOut === undefined) throw new Error("header menu has no Sign out button");
    await user.click(menuSignOut);
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    // Session-scoped link labels must not survive sign-out.
    expect(clearLinkLabelCache).toHaveBeenCalled();
  });

  it("reaches from the phone drawer what wide screens keep in the header", async () => {
    const user = userEvent.setup();
    useShellBackend();
    server.use(
      http.get("/api/v1/me", () =>
        HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
      ),
    );
    renderShell("/app/test.Customer");
    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Open header menu" }));
    const menu = await screen.findByRole("dialog", { name: "Header menu" });
    for (const name of ["Profile", "My files", "Users", "Access control", "Theme", "Workflows"]) {
      expect(within(menu).getByRole("link", { name })).toBeInTheDocument();
    }
    // The browser's own bars follow the switch.
    const bar = document.createElement("meta");
    bar.name = "theme-color";
    document.head.append(bar);
    document.documentElement.style.setProperty("--card", "white");
    await user.click(within(menu).getByRole("button", { name: /Toggle theme/ }));
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(bar.content).toBe("white");
    bar.remove();
    document.documentElement.removeAttribute("style");
    await user.click(within(menu).getByRole("link", { name: "Apps" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Header menu" })).not.toBeInTheDocument(),
    );
  });

  it.each([
    ["/app/files", "My files"],
    ["/app/admin/access", "Access control"],
    ["/app/admin/theme", "Theme"],
    ["/app/admin/workflows", "Workflows"],
  ])("closes the drawer on the way to %s and names the page", async (path, name) => {
    const user = userEvent.setup();
    useShellBackend();
    server.use(
      http.get("/api/v1/me", () =>
        HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1", roles: ["Tenant Admin"] }),
      ),
    );
    renderShell("/app/test.Customer");
    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    const titleBar = screen.getAllByRole("banner").at(-1) as HTMLElement;
    expect(titleBar).toHaveTextContent("Customers");

    await user.click(screen.getByRole("button", { name: "Open header menu" }));
    const menu = await screen.findByRole("dialog", { name: "Header menu" });
    const link = within(menu).getByRole("link", { name });
    expect(link).toHaveAttribute("href", path);
    await user.click(link);

    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Header menu" })).not.toBeInTheDocument(),
    );
    expect(titleBar).toHaveTextContent(name);
  });

  it("names the list, not the record, in the title bar of a record", async () => {
    useShellBackend();
    renderShell("/app/test.Customer/rec-1");
    expect(await screen.findByRole("heading", { name: "Acme" })).toBeVisible();
    await waitFor(() =>
      expect(screen.getAllByRole("banner").at(-1)).toHaveTextContent("Customers"),
    );
  });

  it("shows the app's name in the title bar of a module page it does not know", async () => {
    useShellBackend();
    frontendRegistry.registerModule({
      name: "warehouse",
      routes: [{ path: "/warehouse/floor-plan", component: () => <h1>Floor plan</h1> }],
    });
    onTestFinished(() => void frontendRegistry.unregisterModule("warehouse"));
    renderShell("/warehouse/floor-plan");
    expect(await screen.findByRole("heading", { name: "Floor plan" })).toBeVisible();
    expect(screen.getAllByRole("banner").at(-1)).toHaveTextContent("JustERP");
  });

  it("falls back to the entity list while navigation 404s", async () => {
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
      ...sidecar.handlers(),
      http.get("/api/v1/meta/navigation", () => {
        return HttpResponse.json({ title: "not found" }, { status: 404 });
      }),
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        formView: customerFormView,
        listView: customerListView,
        records: customerRecords,
      }),
    );
    renderShell("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(nav).toHaveTextContent("Entities");
    expect(nav).toHaveTextContent("Customer");
  });

  it("explains a navigation 403 with retry instead of an empty sidebar", async () => {
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
      ...sidecar.handlers(),
      http.get("/api/v1/meta/navigation", () => {
        return HttpResponse.json({ title: "forbidden" }, { status: 403 });
      }),
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        formView: customerFormView,
        listView: customerListView,
        records: customerRecords,
      }),
    );
    renderShell("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(await screen.findByRole("alert")).toHaveTextContent("forbidden");
    expect(nav).toBeVisible();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(screen.getByRole("alert")).toBeVisible();
  });
});
