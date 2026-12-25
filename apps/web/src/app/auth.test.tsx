import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { AppRoutes } from "../App.js";
import { companyMeta, companyRecords, customerMeta, customerRecords } from "../test/fixtures.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { AuthProvider } from "./auth.js";

const ENTITY = "test.Customer";
let sidecar = new FakeAuthSidecar();

beforeEach(() => {
  sidecar = new FakeAuthSidecar();
  server.use(...sidecar.handlers());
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

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password");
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
    const seen: (string | null)[] = [];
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
    expect(seen.every((header) => header?.startsWith("Bearer ey") === true)).toBe(true);
    expect(sidecar.callsTo("sign-in")[0]?.body).toEqual({
      email: "test@example.com",
      password: "secret",
    });
  });

  it("tells an account without a tenant to use its invitation link", async () => {
    sidecar.account.tenantId = null;
    const user = userEvent.setup();
    renderAppRoutes("/login");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This account does not belong to any tenant yet",
    );
  });

  it("restores an existing sidecar session on load", async () => {
    sidecar.signedIn = true;
    renderAppRoutes("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    expect(sidecar.callsTo("token").length).toBeGreaterThan(0);
  });

  it("signs out back to /login and drops the tenant favicon", async () => {
    const user = userEvent.setup();
    sidecar.signedIn = true;
    renderAppRoutes("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    // Simulate a tenant favicon installed by the shell.
    const link = document.createElement("link");
    link.id = "justerp-favicon";
    link.rel = "icon";
    link.href = "blob:previous-tenant";
    document.head.appendChild(link);
    window.localStorage.setItem("justerp-tenant-theme:tenant-1", "{}");

    await user.click(screen.getByRole("button", { name: /sign out/i }));
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    expect(document.getElementById("justerp-favicon")).toBeNull();
    expect(sidecar.callsTo("sign-out")).toHaveLength(1);
    // Nothing of the user stays behind on a shared device.
    await waitFor(() =>
      expect(window.localStorage.getItem("justerp-tenant-theme:tenant-1")).toBeNull(),
    );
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
