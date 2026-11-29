import { useUiStore } from "@justerp/engine";
import { clearLinkLabelCache } from "@justerp/ui";
import type { Session as SupabaseSession, User as SupabaseUser } from "@supabase/supabase-js";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { customerMeta } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { TenantSwitcher } from "./TenantSwitcher.js";

const ENTITY = "test.Customer";

const fakeAuth = {
  refreshSession: vi.fn(async () => ({
    data: {
      session: {
        access_token: "new-token",
        user: { id: "user-1", email: "test@example.com" } as SupabaseUser,
      } as SupabaseSession,
    },
    error: null,
  })),
};

vi.mock("./supabaseClient.js", () => ({
  getSupabase: () => ({ auth: fakeAuth }),
  resetSupabaseForTests: () => undefined,
}));

vi.mock("@justerp/ui", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@justerp/ui")>();
  return { ...mod, clearLinkLabelCache: vi.fn() };
});

beforeEach(() => {
  fakeAuth.refreshSession.mockClear();
  vi.mocked(clearLinkLabelCache).mockClear();
  server.use(...fakeBackend(ENTITY, { meta: customerMeta }));
});

describe("TenantSwitcher", () => {
  it("lists memberships and switches to the picked tenant", async () => {
    const user = userEvent.setup();
    const switches: string[] = [];
    // First match wins: overrides go before the fake backend. After the
    // switch the refreshed session resolves `/me` to the new tenant.
    server.resetHandlers();
    server.use(
      http.post("/api/v1/session/switch-tenant", async ({ request }) => {
        switches.push(((await request.json()) as { tenant_id: string }).tenant_id);
        return new HttpResponse(null, { status: 204 });
      }),
      http.get("/api/v1/me", () => {
        return HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-2" });
      }),
      ...fakeBackend(ENTITY, { meta: customerMeta }),
    );
    const before = useUiStore.getState().toasts.length;
    renderWithProviders(<TenantSwitcher />);

    expect(screen.getByLabelText("Active tenant")).toHaveTextContent("tenant-1");
    await user.click(screen.getByRole("button", { name: "Switch tenant" }));
    expect(await screen.findByRole("dialog", { name: "Switch tenant" })).toBeVisible();
    // Memberships render by name and slug, not raw UUIDs.
    expect(await screen.findByRole("radio", { name: /Acme.*acme/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Globex.*globex/ })).toBeInTheDocument();
    expect(screen.queryByPlaceholderText("Tenant UUID")).toBeNull();
    await user.click(screen.getByRole("radio", { name: /Globex.*globex/ }));
    await user.click(screen.getByRole("button", { name: /^Switch$/ }));

    await waitFor(() => expect(switches).toEqual(["tenant-2"]));
    await waitFor(() => expect(fakeAuth.refreshSession).toHaveBeenCalledTimes(1));
    // Tenant-scoped link labels must not survive the switch.
    await waitFor(() => expect(clearLinkLabelCache).toHaveBeenCalledTimes(1));
    // The refreshed session carries the new tenant claim into the store.
    await waitFor(() =>
      expect(screen.getByLabelText("Active tenant")).toHaveTextContent("tenant-2"),
    );
    expect(useUiStore.getState().toasts.length).toBe(before + 1);
    expect(useUiStore.getState().toasts.at(-1)?.title).toBe("Tenant switched");
  });

  it("says so when there is only one membership", async () => {
    const user = userEvent.setup();
    server.resetHandlers();
    server.use(
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        tenants: [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }],
      }),
    );
    renderWithProviders(<TenantSwitcher />);

    await user.click(screen.getByRole("button", { name: "Switch tenant" }));
    expect(await screen.findByRole("dialog", { name: "Switch tenant" })).toBeVisible();
    expect(await screen.findByText("This is your only tenant.")).toBeInTheDocument();
  });

  it("closes the dialog on Escape", async () => {
    const user = userEvent.setup();
    renderWithProviders(<TenantSwitcher />);

    await user.click(screen.getByRole("button", { name: "Switch tenant" }));
    expect(await screen.findByRole("dialog", { name: "Switch tenant" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Switch tenant" })).toBeNull());
  });

  it("keeps the session on a 403 and explains the failure", async () => {
    const user = userEvent.setup();
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
      http.post("/api/v1/session/switch-tenant", () => {
        return HttpResponse.json(
          { title: "Not a member of the requested tenant" },
          { status: 403 },
        );
      }),
      ...fakeBackend(ENTITY, { meta: customerMeta }),
    );
    renderWithProviders(<TenantSwitcher />);

    await user.click(screen.getByRole("button", { name: "Switch tenant" }));
    expect(await screen.findByRole("dialog", { name: "Switch tenant" })).toBeVisible();
    await user.click(await screen.findByRole("radio", { name: /Globex.*globex/ }));
    await user.click(screen.getByRole("button", { name: /^Switch$/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Not a member of the requested tenant",
    );
    expect(fakeAuth.refreshSession).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Active tenant")).toHaveTextContent("tenant-1");
  });
});
