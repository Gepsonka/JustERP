import { I18nProvider, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../app/auth.js";
import { sessionTenantsKey } from "../app/useTenantMemberships.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { noContent } from "../test/msw/noContent.js";
import { server } from "../test/msw/server.js";
import { testI18nMessages } from "../test/render.js";
import { ProfilePage } from "./ProfilePage.js";

let sidecar = new FakeAuthSidecar({ signedIn: true });

const PROFILE = {
  id: "user-2",
  email: "member@test.example",
  display_name: "Member",
  user_type: "system",
  roles: ["Sales User"],
  language: "en",
  time_zone: "Europe/Vienna",
  default_company_id: null,
  last_sign_in_at: "2026-10-30T10:00:00Z",
};

function stubBackend(seen: { body: Record<string, unknown> | null }): void {
  seen.body = null;
  server.use(
    http.get("/api/v1/profile", () => HttpResponse.json(PROFILE)),
    http.patch("/api/v1/profile", async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      seen.body = body;
      return HttpResponse.json({ ...PROFILE, ...body });
    }),
    http.post("/api/v1/profile/sign-out-everywhere", () => noContent()),
    http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1" })),
  );
}

function renderPage(): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
        <AuthProvider>
          <MemoryRouter initialEntries={["/app/profile"]}>
            <Routes>
              <Route path="/app/profile" element={<ProfilePage />} />
              <Route path="/login" element={<p>Signed out</p>} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </I18nProvider>
    </QueryClientProvider>,
  );
  return client;
}

beforeEach(() => {
  useSessionStore.getState().clearSession();
  useSessionStore
    .getState()
    .setSession({ tenantId: "tenant-1", userId: "user-2", roles: ["Sales User"] });
  sidecar = new FakeAuthSidecar({ signedIn: true });
  server.use(...sidecar.handlers());
});

describe("ProfilePage", () => {
  it("loads and saves the caller's own profile", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByDisplayValue("Member")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("Display name"));
    await user.type(screen.getByLabelText("Display name"), "Renamed");
    await user.click(screen.getByRole("button", { name: "Save profile" }));

    await waitFor(() => {
      expect(seen.body?.display_name).toBe("Renamed");
    });
  });

  it("leaves the time zone alone until it is changed", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    renderPage();
    expect(await screen.findByRole("combobox", { name: /Time zone/ })).toHaveTextContent(
      "Europe/Vienna",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(seen.body).not.toBeNull());
    expect(seen.body).not.toHaveProperty("time_zone");
  });

  it("finds a time zone by its name, and can go back to the company's", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    const client = renderPage();
    const picker = await screen.findByRole("combobox", { name: /Time zone/ });
    client.setQueryData(sessionTenantsKey, []);
    await user.click(picker);
    await user.keyboard("new york");
    await user.click(await screen.findByRole("option", { name: /America\/New York/ }));
    await user.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(seen.body?.time_zone).toBe("America/New_York"));
    // The whole app shows times in the new zone at once: the shell reads it again.
    await waitFor(() => expect(client.getQueryState(sessionTenantsKey)?.isInvalidated).toBe(true));

    stubBackend(seen);
    await user.click(screen.getByRole("button", { name: /Clear/ }));
    await user.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(seen.body).not.toBeNull());
    expect(seen.body?.time_zone).toBeNull();
  });

  it("does not offer the names that the server refuses", async () => {
    stubBackend({ body: null });
    vi.spyOn(Intl, "supportedValuesOf").mockReturnValue(["CET", "EET", "Europe/Riga", "MET"]);
    renderPage();
    await userEvent.click(await screen.findByRole("combobox", { name: /Time zone/ }));
    expect(await screen.findByRole("option", { name: "Europe/Riga" })).toBeInTheDocument();
    for (const name of ["CET", "EET", "MET"]) {
      expect(screen.queryByRole("option", { name })).not.toBeInTheDocument();
    }
    vi.restoreAllMocks();
  });

  it("changes the password with the current one through the auth sidecar", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    await screen.findByDisplayValue("Member");
    await user.type(screen.getByLabelText("Current password"), "secret");
    await user.type(screen.getByLabelText("New password"), "new-secret-1");
    const passwordForm = screen.getByLabelText("New password").closest("form");
    expect(passwordForm).not.toBeNull();
    await user.click(within(passwordForm!).getByRole("button", { name: "Change" }));

    await waitFor(() => {
      expect(screen.getByText("Password changed.")).toBeInTheDocument();
    });
    expect(sidecar.callsTo("change-password")[0]?.body).toEqual({
      currentPassword: "secret",
      newPassword: "new-secret-1",
      revokeOtherSessions: true,
    });
  });

  it("shows the sidecar's error for a wrong current password", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    await screen.findByDisplayValue("Member");
    await user.type(screen.getByLabelText("Current password"), "not-it");
    await user.type(screen.getByLabelText("New password"), "new-secret-1");
    const passwordForm = screen.getByLabelText("New password").closest("form");
    await user.click(
      within(passwordForm as HTMLFormElement).getByRole("button", { name: "Change" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid password");
  });

  it("asks the sidecar to confirm a new email address", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    await screen.findByDisplayValue("Member");
    await user.type(screen.getByLabelText("New email"), "renamed@test.example");
    const emailForm = screen.getByLabelText("New email").closest("form");
    await user.click(within(emailForm as HTMLFormElement).getByRole("button", { name: "Change" }));

    expect(
      await screen.findByText(/Confirmation sent to your current address/),
    ).toBeInTheDocument();
    expect(sidecar.callsTo("change-email")[0]?.body).toMatchObject({
      newEmail: "renamed@test.example",
    });
  });

  it("signs out everywhere and leaves the app", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    await screen.findByDisplayValue("Member");
    await user.click(screen.getByRole("button", { name: "Sign out everywhere" }));

    expect(await screen.findByText("Signed out")).toBeInTheDocument();
    expect(sidecar.callsTo("sign-out")).toHaveLength(1);
    expect(useSessionStore.getState().accessToken).toBeNull();
  });
});
