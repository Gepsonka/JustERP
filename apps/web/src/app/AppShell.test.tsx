import { http, HttpResponse } from "msw";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Session as SupabaseSession, User as SupabaseUser } from "@supabase/supabase-js";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App.js";
import { clearLinkLabelCache } from "@justerp/ui";
import { AuthProvider } from "./auth.js";
import { renderWithProviders } from "../test/render.js";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";

const ENTITY = "test.Customer";
const SESSION_USER = { id: "user-1", email: "test@example.com" } as SupabaseUser;
const SESSION = { access_token: "test-token", user: SESSION_USER } as SupabaseSession;

const fakeAuth = {
  getSession: vi.fn(async () => ({ data: { session: SESSION }, error: null })),
  onAuthStateChange: vi.fn(() => ({
    data: { subscription: { unsubscribe: () => undefined } },
  })),
  signInWithPassword: vi.fn(),
  signOut: vi.fn(async () => ({ error: null })),
};

vi.mock("@justerp/ui", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@justerp/ui")>();
  return { ...mod, clearLinkLabelCache: vi.fn() };
});

vi.mock("./supabaseClient.js", () => {
  function stubChannel() {
    const channel = {
      on: () => channel,
      subscribe: () => channel,
      unsubscribe: () => undefined,
    };
    return channel;
  }
  return {
    getSupabase: () => ({ auth: fakeAuth, channel: () => stubChannel() }),
    resetSupabaseForTests: () => undefined,
  };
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
  fakeAuth.getSession.mockReset();
  fakeAuth.getSession.mockResolvedValue({ data: { session: SESSION }, error: null });
  fakeAuth.signOut.mockClear();
  vi.mocked(clearLinkLabelCache).mockClear();
});

function renderShell(route: string): void {
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
    </AuthProvider>,
    { route },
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
    expect(screen.getByLabelText("Active tenant")).toHaveTextContent("tenant-1");
    expect(screen.getByRole("button", { name: /sign out/i })).toBeVisible();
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

  it("falls back to the entity list while navigation 404s", async () => {
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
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
