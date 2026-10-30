import { http, HttpResponse } from "msw";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Session as SupabaseSession, User as SupabaseUser } from "@supabase/supabase-js";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useUiStore } from "@justerp/engine";
import { TenantSwitcher } from "./TenantSwitcher.js";
import { renderWithProviders } from "../test/render.js";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { customerMeta } from "../test/fixtures.js";

const ENTITY = "crm.Customer";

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

beforeEach(() => {
  fakeAuth.refreshSession.mockClear();
  server.use(...fakeBackend(ENTITY, { meta: customerMeta }));
});

describe("TenantSwitcher", () => {
  it("shows the active tenant and switches on submit", async () => {
    const user = userEvent.setup();
    let switches = 0;
    // First match wins: overrides go before the fake backend. After the
    // switch the refreshed session resolves `/me` to the new tenant.
    server.resetHandlers();
    server.use(
      http.post("/api/v1/session/switch-tenant", () => {
        switches += 1;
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
    await user.type(screen.getByPlaceholderText("Tenant UUID"), "tenant-2");
    await user.click(screen.getByRole("button", { name: /^Switch$/ }));

    await waitFor(() => expect(switches).toBe(1));
    await waitFor(() => expect(fakeAuth.refreshSession).toHaveBeenCalledTimes(1));
    // The refreshed session carries the new tenant claim into the store.
    await waitFor(() =>
      expect(screen.getByLabelText("Active tenant")).toHaveTextContent("tenant-2"),
    );
    expect(useUiStore.getState().toasts.length).toBe(before + 1);
    expect(useUiStore.getState().toasts.at(-1)?.title).toBe("Tenant switched");
  });

  it("keeps the session on a 401 and explains the failure", async () => {
    const user = userEvent.setup();
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
      http.post("/api/v1/session/switch-tenant", () => {
        return HttpResponse.json({ title: "not a member of this tenant" }, { status: 401 });
      }),
      ...fakeBackend(ENTITY, { meta: customerMeta }),
    );
    renderWithProviders(<TenantSwitcher />);

    await user.click(screen.getByRole("button", { name: "Switch tenant" }));
    expect(await screen.findByRole("dialog", { name: "Switch tenant" })).toBeVisible();
    await user.type(screen.getByPlaceholderText("Tenant UUID"), "tenant-9");
    await user.click(screen.getByRole("button", { name: /^Switch$/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent("not a member of this tenant");
    expect(fakeAuth.refreshSession).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Active tenant")).toHaveTextContent("tenant-1");
  });
});
