import { I18nProvider, useSessionStore } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { axe } from "vitest-axe";
import { server } from "../test/msw/server.js";
import { testI18nMessages } from "../test/render.js";
import { UsersPage } from "./UsersPage.js";

const ADMIN = { tenantId: "tenant-1", userId: "user-1", roles: ["Tenant Admin"] as string[] };

const MEMBERS = {
  users: [
    {
      id: "user-1",
      email: "admin@test.example",
      display_name: "Admin",
      is_active: true,
      user_type: "system",
      roles: ["Tenant Admin"],
      role_ids: ["role-1"],
      role_profiles: [],
      role_profile_ids: [],
      module_profiles: [],
      module_profile_ids: [],
      last_sign_in_at: "2026-10-30T10:00:00Z",
      member_since: "2026-10-01T10:00:00Z",
      deactivated_at: null,
    },
  ],
  total: 1,
};

const ASSIGNABLES = {
  roles: [
    { id: "role-1", name: "Tenant Admin" },
    { id: "role-2", name: "Sales User" },
  ],
  role_profiles: [{ id: "rp-1", name: "Warehouse Staff" }],
  module_profiles: [],
};

function stubBackend(): void {
  server.use(
    http.get("/api/v1/users", ({ request }) => {
      const url = new URL(request.url);
      const search = (url.searchParams.get("search") ?? "").toLowerCase();
      const users =
        search === ""
          ? MEMBERS.users
          : MEMBERS.users.filter((user) =>
              // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
              `${user.email} ${user.display_name ?? ""}`.toLowerCase().includes(search),
            );
      return HttpResponse.json({ users, total: users.length });
    }),
    http.get("/api/v1/users/assignables", () => HttpResponse.json(ASSIGNABLES)),
    http.get("/api/v1/invitations", () => HttpResponse.json({ invitations: [], total: 0 })),
    http.post("/api/v1/users/invite", async ({ request }) => {
      const body = (await request.json()) as { email: string; role_ids: string[] };
      return HttpResponse.json(
        {
          id: "inv-1",
          email: body.email,
          status: "pending",
          role_ids: body.role_ids,
          role_names: ["Sales User"],
          role_profile_id: null,
          role_profile_name: null,
          module_profile_id: null,
          module_profile_name: null,
          user_type: "system",
          email_sent: true,
          expires_at: null,
          created_at: null,
          accepted_at: null,
        },
        { status: 201 },
      );
    }),
  );
}

function renderPage(): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
        <MemoryRouter>
          <UsersPage />
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useSessionStore.getState().clearSession();
  vi.clearAllMocks();
});

describe("UsersPage", () => {
  it("refuses non-admin users with a 403 message", () => {
    useSessionStore
      .getState()
      .setSession({ tenantId: "tenant-1", userId: "user-2", roles: ["Sales User"] });
    renderPage();

    expect(screen.getByText("User management needs the Tenant Admin role.")).toBeInTheDocument();
  });

  it("lists members with status badges and search", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubBackend();
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("admin@test.example")).toBeInTheDocument();
    const tables = screen.getAllByRole("table");
    const first = tables[0];
    expect(first).toBeDefined();
    if (first !== undefined) {
      expect(within(first).getByText("Tenant Admin")).toBeInTheDocument();
      expect(within(first).getByText("Active")).toBeInTheDocument();
    }

    await user.type(screen.getByLabelText("Search"), "nomatch");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => {
      expect(screen.getByText("No members match.")).toBeInTheDocument();
    });
  });

  it("invites a colleague through the dialog", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubBackend();
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: "Invite user" }));
    await user.type(screen.getByLabelText("Email"), "new@test.example");
    await user.click(screen.getByLabelText("Sales User"));
    await user.click(screen.getByRole("button", { name: "Send invite" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
  });

  it("shows invite validation errors inline", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubBackend();
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: "Invite user" }));
    await user.type(screen.getByLabelText("Email"), "new@test.example");
    await user.click(screen.getByRole("button", { name: "Send invite" }));

    expect(
      await screen.findByText("Choose at least one role or a role profile."),
    ).toBeInTheDocument();
  });

  it("has no axe violations on the loaded page", async () => {
    useSessionStore.getState().setSession(ADMIN);
    stubBackend();
    const { container } = renderPage();
    await screen.findByText("admin@test.example");
    expect((await axe(container)).violations).toEqual([]);
  });
});

describe("UsersPage responsive", () => {
  it("renders at 375px without horizontal overflow", async () => {
    Object.defineProperty(window, "innerWidth", { value: 375, configurable: true });
    useSessionStore.getState().setSession(ADMIN);
    stubBackend();
    renderPage();
    expect(await screen.findByText("Members")).toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(375 + 1);
  });
});
