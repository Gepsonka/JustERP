import { http, HttpResponse } from "msw";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Session as SupabaseSession, User as SupabaseUser } from "@supabase/supabase-js";
import { AppRoutes } from "../App.js";
import { AuthProvider } from "./auth.js";
import { renderWithProviders } from "../test/render.js";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { companyMeta, companyRecords, customerMeta, customerRecords } from "../test/fixtures.js";

const ENTITY = "test.Customer";
const SESSION_USER = { id: "user-1", email: "test@example.com" } as SupabaseUser;
const SESSION = { access_token: "test-token", user: SESSION_USER } as SupabaseSession;

const callbacks: Array<(event: string, session: SupabaseSession | null) => void> = [];
interface GetSessionResult {
  data: { session: SupabaseSession | null };
  error: null;
}
const fakeAuth = {
  getSession: vi.fn<() => Promise<GetSessionResult>>(async () => ({
    data: { session: null },
    error: null,
  })),
  onAuthStateChange: vi.fn((callback: (event: string, session: SupabaseSession | null) => void) => {
    callbacks.push(callback);
    return { data: { subscription: { unsubscribe: () => undefined } } };
  }),
  signInWithPassword: vi.fn(async ({ password }: { password: string }) => {
    if (password === "secret") {
      return { data: { session: SESSION }, error: null };
    }
    return { data: { session: null }, error: { message: "Invalid login credentials" } };
  }),
  signOut: vi.fn(async () => ({ error: null })),
};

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

beforeEach(() => {
  callbacks.length = 0;
  fakeAuth.getSession.mockReset();
  fakeAuth.getSession.mockResolvedValue({ data: { session: null }, error: null });
  fakeAuth.signInWithPassword.mockClear();
  fakeAuth.signOut.mockClear();
  server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
  server.use(...fakeBackend("core.Company", { meta: companyMeta, records: companyRecords }));
});

function renderAppRoutes(route: string): void {
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
    </AuthProvider>,
    { route },
  );
}

describe("auth shell", () => {
  it("redirects signed-out visitors to /login", async () => {
    renderAppRoutes("/app/test.Customer");
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  });

  it("shows an error for bad credentials and stays on /login", async () => {
    const user = userEvent.setup();
    renderAppRoutes("/login");

    // Auth status resolves async; the form is disabled until then.
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid login credentials");
  });

  it("signs in with good credentials and lands on the list", async () => {
    const user = userEvent.setup();
    renderAppRoutes("/login");

    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Company" })).toBeVisible();
  });

  it("attaches the fresh session token to the /me handshake on sign-in", async () => {
    const seen: Array<string | null> = [];
    server.use(
      http.get("/api/v1/me", ({ request }) => {
        seen.push(request.headers.get("authorization"));
        return HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1" });
      }),
    );
    const user = userEvent.setup();
    renderAppRoutes("/login");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Company" })).toBeVisible();
    // Regression: syncSession used to call /me before the token was stored,
    // so the real backend 401d and bounced every sign-in back to /login.
    expect(seen.length).toBeGreaterThan(0);
    expect(seen).toContain("Bearer test-token");
  });

  it("signs out back to /login and drops the tenant favicon", async () => {
    const user = userEvent.setup();
    fakeAuth.getSession.mockResolvedValue({ data: { session: SESSION }, error: null });
    renderAppRoutes("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    // Simulate a tenant favicon installed by the shell.
    const link = document.createElement("link");
    link.id = "justerp-favicon";
    link.rel = "icon";
    link.href = "blob:previous-tenant";
    document.head.appendChild(link);

    await user.click(screen.getByRole("button", { name: /sign out/i }));
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    expect(document.getElementById("justerp-favicon")).toBeNull();
  });

  it("returns to the ?next= path after sign-in", async () => {
    const user = userEvent.setup();
    renderAppRoutes("/login?next=/app/test.Customer/new");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "New Customer" })).toBeVisible();
  });
});

describe("afterLoginPath", () => {
  it("prefers guard state, rejects unsafe ?next=", async () => {
    const { afterLoginPath } = await import("./LoginPage.js");
    expect(afterLoginPath({ from: "/app/sales.Order" }, "/app/test.Customer")).toBe(
      "/app/sales.Order",
    );
    expect(afterLoginPath(null, "/app/test.Customer/new")).toBe("/app/test.Customer/new");
    expect(afterLoginPath(null, "https://evil.example/phish")).toBe("/app/core.Company");
    expect(afterLoginPath(null, "//evil.example/phish")).toBe("/app/core.Company");
    expect(afterLoginPath(null, null)).toBe("/app/core.Company");
  });
});
