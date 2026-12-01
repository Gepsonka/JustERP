import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useSessionStore } from "@justerp/engine";
import { I18nProvider } from "@justerp/engine";
import { testI18nMessages } from "../test/render.js";
import { server } from "../test/msw/server.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { AcceptInvitationPage } from "./AcceptInvitationPage.js";

let sidecar = new FakeAuthSidecar({ signedIn: true, account: { tenantId: null } });

const PENDING = [
  {
    invitation_id: "inv-1",
    tenant_id: "tenant-9",
    tenant_name: "Acme",
    tenant_slug: "acme",
    roles: ["Sales User"],
    role_profile_name: null,
    user_type: "system",
    expires_at: "2026-11-07T00:00:00Z",
    created_at: "2026-10-31T00:00:00Z",
  },
];

function stubBackend(): void {
  server.use(
    http.get("/api/v1/invitations/pending", () => HttpResponse.json(PENDING)),
    http.post("/api/v1/invitations/accept", () => HttpResponse.json({ tenant_id: "tenant-9" })),
  );
}

function renderPage(route = "/accept-invitation"): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
        <MemoryRouter initialEntries={[route]}>
          <Routes>
            <Route path="/accept-invitation" element={<AcceptInvitationPage />} />
            <Route path="/" element={<p>Home</p>} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useSessionStore.getState().clearSession();
  sidecar = new FakeAuthSidecar({ signedIn: true, account: { tenantId: null } });
  server.use(...sidecar.handlers());
});

describe("AcceptInvitationPage", () => {
  it("lists pending invitations and accepts one with a fresh token", async () => {
    stubBackend();
    server.use(
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-9" })),
    );
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    // The invitee's token reaches the invitation endpoints without a tenant.
    expect(useSessionStore.getState().accessToken).not.toBeNull();
    const before = sidecar.callsTo("token").length;
    sidecar.account.tenantId = "tenant-9";
    await user.click(screen.getByRole("button", { name: "Accept and join" }));

    expect(await screen.findByText("Home")).toBeInTheDocument();
    expect(sidecar.callsTo("token").length).toBeGreaterThan(before);
    expect(useSessionStore.getState().tenantId).toBe("tenant-9");
  });

  it("sets a password from the invitation link, then signs in", async () => {
    stubBackend();
    sidecar.signedIn = false;
    sidecar.account.password = "";
    sidecar.resetTokens.add("invite-token");
    const user = userEvent.setup();
    renderPage("/accept-invitation?token=invite-token");

    await user.type(await screen.findByLabelText("Your email address"), "test@example.com");
    await user.type(screen.getByLabelText("Choose a password"), "new-secret-1");
    await user.click(screen.getByRole("button", { name: "Set password and continue" }));

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(sidecar.callsTo("reset-password")[0]?.body).toEqual({
      token: "invite-token",
      newPassword: "new-secret-1",
    });
    expect(sidecar.callsTo("sign-in")[0]?.body).toEqual({
      email: "test@example.com",
      password: "new-secret-1",
    });
  });

  it("rejects a short password before calling the sidecar", async () => {
    sidecar.signedIn = false;
    const user = userEvent.setup();
    renderPage("/accept-invitation?token=invite-token");

    await user.type(await screen.findByLabelText("Your email address"), "test@example.com");
    await user.type(screen.getByLabelText("Choose a password"), "short");
    await user.click(screen.getByRole("button", { name: "Set password and continue" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Use at least 8 characters.");
    expect(sidecar.callsTo("reset-password")).toHaveLength(0);
  });

  it("shows the sidecar's error for a used or expired link", async () => {
    sidecar.signedIn = false;
    const user = userEvent.setup();
    renderPage("/accept-invitation?token=stale-token");

    await user.type(await screen.findByLabelText("Your email address"), "test@example.com");
    await user.type(screen.getByLabelText("Choose a password"), "new-secret-1");
    await user.click(screen.getByRole("button", { name: "Set password and continue" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid token");
    expect(sidecar.callsTo("sign-in")).toHaveLength(0);
  });

  it("asks a signed-out visitor without a link to sign in", async () => {
    sidecar.signedIn = false;
    renderPage();

    expect(await screen.findByRole("link", { name: "Sign in" })).toHaveAttribute(
      "href",
      "/login?next=/accept-invitation",
    );
  });

  it("shows an empty state without invitations", async () => {
    server.use(http.get("/api/v1/invitations/pending", () => HttpResponse.json([])));
    renderPage();

    expect(await screen.findByText("No pending invitations for your address.")).toBeInTheDocument();
  });
});
