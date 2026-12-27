import { I18nProvider, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { axe } from "vitest-axe";
import { noContent } from "../test/msw/noContent.js";
import { server } from "../test/msw/server.js";
import { testI18nMessages } from "../test/render.js";
import { UserDetailPage } from "./UserDetailPage.js";

const ADMIN = { tenantId: "tenant-1", userId: "user-1", roles: ["Tenant Admin"] as string[] };

const MEMBER = {
  id: "user-2",
  email: "member@test.example",
  display_name: "Member",
  is_active: true,
  user_type: "system",
  roles: ["Sales User"],
  role_ids: ["role-2"],
  role_profiles: [],
  role_profile_ids: [],
  module_profiles: [],
  module_profile_ids: [],
  last_sign_in_at: "2026-10-30T10:00:00Z",
  member_since: "2026-10-01T10:00:00Z",
  deactivated_at: null,
};

function stubBackend(seen: { signedOut: boolean; deactivated: boolean }): void {
  seen.signedOut = false;
  seen.deactivated = false;
  server.use(
    http.get("/api/v1/users/user-2", () =>
      HttpResponse.json(seen.deactivated ? { ...MEMBER, is_active: false } : MEMBER),
    ),
    http.get("/api/v1/users/assignables", () =>
      HttpResponse.json({
        roles: [
          { id: "role-1", name: "Tenant Admin" },
          { id: "role-2", name: "Sales User" },
        ],
        role_profiles: [],
        module_profiles: [],
      }),
    ),
    http.get("/api/v1/users/user-2/sessions", () =>
      HttpResponse.json({ user_id: "user-2", last_sign_in_at: null, sessions: [] }),
    ),
    http.patch("/api/v1/users/user-2", () =>
      HttpResponse.json({ ...MEMBER, display_name: "Renamed" }),
    ),
    http.post("/api/v1/users/user-2/deactivate", () => {
      seen.deactivated = true;
      return HttpResponse.json({ ...MEMBER, is_active: false });
    }),
    http.post("/api/v1/users/user-2/sign-out", () => {
      seen.signedOut = true;
      return HttpResponse.json({ revoked: 2 });
    }),
    http.post("/api/v1/users/user-2/force-password-reset", () => noContent()),
  );
}

function renderPage(): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
        <MemoryRouter initialEntries={["/app/admin/users/user-2"]}>
          <Routes>
            <Route path="/app/admin/users/:id" element={<UserDetailPage />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useSessionStore.getState().clearSession();
});

const seenState = (): { signedOut: boolean; deactivated: boolean } => ({
  signedOut: false,
  deactivated: false,
});

describe("UserDetailPage", () => {
  it("refuses non-admin users with a 403 message", () => {
    useSessionStore
      .getState()
      .setSession({ tenantId: "tenant-1", userId: "user-2", roles: ["Sales User"] });
    renderPage();

    expect(screen.getByText("User management needs the Tenant Admin role.")).toBeInTheDocument();
  });

  it("shows roles, sessions and lifecycle actions", async () => {
    const seen = seenState();
    useSessionStore.getState().setSession(ADMIN);
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("member@test.example")).toBeInTheDocument();
    expect(screen.getByText(/Effective roles: Sales User/)).toBeInTheDocument();
    expect(await screen.findByText("No active sessions.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Sign out everywhere" }));
    await waitFor(() => {
      expect(seen.signedOut).toBe(true);
    });
  });

  it("deactivates with confirmation", async () => {
    const seen = seenState();
    useSessionStore.getState().setSession(ADMIN);
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    await screen.findByText("member@test.example");
    await user.click(screen.getByRole("button", { name: "Deactivate" }));
    await user.click(screen.getByRole("button", { name: /^Deactivate$/ }));
    await waitFor(() => {
      expect(seen.deactivated).toBe(true);
    });
  });

  it("has no axe violations", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubBackend(seenState());
    const { container } = renderPage();
    await screen.findByText("member@test.example");
    expect((await axe(container)).violations).toEqual([]);
  });
});
