import userEvent from "@testing-library/user-event";
import { render, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { I18nProvider, useSessionStore } from "@justerp/engine";
import { testI18nMessages } from "../test/render.js";
import { server } from "../test/msw/server.js";
import { ProfilePage } from "./ProfilePage.js";

const { mockUpdateUser, mockSignOut } = vi.hoisted(() => ({
  mockUpdateUser: vi.fn(),
  mockSignOut: vi.fn(),
}));

vi.mock("../app/supabaseClient.js", () => ({
  getSupabase: () => ({
    auth: {
      updateUser: mockUpdateUser,
      signOut: mockSignOut,
    },
  }),
}));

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
    http.post("/api/v1/profile/sign-out-everywhere", () => new HttpResponse(null, { status: 204 })),
  );
}

function renderPage(): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
        <MemoryRouter>
          <ProfilePage />
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mockUpdateUser.mockResolvedValue({ error: null });
  mockSignOut.mockResolvedValue({});
  useSessionStore.getState().clearSession();
  useSessionStore
    .getState()
    .setSession({ tenantId: "tenant-1", userId: "user-2", roles: ["Sales User"] });
  vi.clearAllMocks();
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
      expect(seen.body?.["display_name"]).toBe("Renamed");
    });
  });

  it("changes the password through Supabase Auth", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    await screen.findByDisplayValue("Member");
    await user.type(screen.getByLabelText("New password"), "new-secret-1");
    const passwordForm = screen.getByLabelText("New password").closest("form");
    expect(passwordForm).not.toBeNull();
    await user.click(
      within(passwordForm as HTMLFormElement).getByRole("button", { name: "Change" }),
    );

    await waitFor(() => {
      expect(screen.getByText("Password changed.")).toBeInTheDocument();
    });
    expect(mockUpdateUser).toHaveBeenCalledWith({ password: "new-secret-1" });
  });

  it("signs out everywhere and leaves the app", async () => {
    const seen: { body: Record<string, unknown> | null } = { body: null };
    stubBackend(seen);
    const user = userEvent.setup();
    renderPage();

    await screen.findByDisplayValue("Member");
    await user.click(screen.getByRole("button", { name: "Sign out everywhere" }));

    await waitFor(() => {
      expect(mockSignOut).toHaveBeenCalledWith({ scope: "global" });
    });
  });
});
