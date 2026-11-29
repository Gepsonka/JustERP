import { I18nProvider } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { testI18nMessages } from "../test/render.js";
import { AcceptInvitationPage } from "./AcceptInvitationPage.js";

const { mockUpdateUser, mockRefreshSession, mockGetSession } = vi.hoisted(() => ({
  mockUpdateUser: vi.fn(),
  mockRefreshSession: vi.fn(),
  mockGetSession: vi.fn(),
}));

vi.mock("../app/supabaseClient.js", () => ({
  getSupabase: () => ({
    auth: {
      getSession: mockGetSession,
      updateUser: mockUpdateUser,
      refreshSession: mockRefreshSession,
    },
  }),
}));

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

function renderPage(): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
        <MemoryRouter>
          <AcceptInvitationPage />
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGetSession.mockResolvedValue({
    data: { session: { access_token: "tok", user: { id: "user-9" } } },
  });
  mockUpdateUser.mockResolvedValue({ error: null });
  mockRefreshSession.mockResolvedValue({});
});

describe("AcceptInvitationPage", () => {
  it("lists pending invitations and accepts one", async () => {
    stubBackend();
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Accept and join" }));

    await waitFor(() => {
      expect(mockRefreshSession).toHaveBeenCalled();
    });
  });

  it("sets a password before accepting", async () => {
    stubBackend();
    const user = userEvent.setup();
    renderPage();

    await screen.findByText("Acme");
    await user.type(screen.getByLabelText("Set a password (optional)"), "new-secret-1");
    await user.click(screen.getByRole("button", { name: "Set" }));

    await waitFor(() => {
      expect(mockUpdateUser).toHaveBeenCalledWith({ password: "new-secret-1" });
    });
  });

  it("shows an empty state without invitations", async () => {
    server.use(http.get("/api/v1/invitations/pending", () => HttpResponse.json([])));
    renderPage();

    expect(await screen.findByText("No pending invitations for your address.")).toBeInTheDocument();
  });
});
