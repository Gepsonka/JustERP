import { useUiStore } from "@justerp/engine";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useState } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { customerMeta } from "../test/fixtures.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { noContent } from "../test/msw/noContent.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { TenantSwitcher, TenantSwitcherDialog } from "./TenantSwitcher.js";

const ENTITY = "test.Customer";

let sidecar = new FakeAuthSidecar({ signedIn: true });

beforeEach(() => {
  sidecar = new FakeAuthSidecar({ signedIn: true });
  server.use(...sidecar.handlers());
  server.use(...fakeBackend(ENTITY, { meta: customerMeta }));
});

/** The button and its dialog, as the shell puts them together. */
function Switcher() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <TenantSwitcher onOpen={() => setOpen(true)} />
      <TenantSwitcherDialog open={open} onOpenChange={setOpen} />
    </>
  );
}

describe("TenantSwitcher", () => {
  it("lists memberships and switches to the picked tenant", async () => {
    const user = userEvent.setup();
    const switches: string[] = [];
    // First match wins: overrides go before the fake backend. After the
    // switch the refreshed session resolves `/me` to the new tenant.
    server.resetHandlers();
    server.use(
      ...sidecar.handlers(),
      http.post("/api/v1/session/switch-tenant", async ({ request }) => {
        switches.push(((await request.json()) as { tenant_id: string }).tenant_id);
        return noContent();
      }),
      http.get("/api/v1/me", () => {
        return HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-2" });
      }),
      ...fakeBackend(ENTITY, { meta: customerMeta }),
    );
    const before = useUiStore.getState().toasts.length;
    renderWithProviders(<Switcher />);

    expect(screen.getByLabelText("Active company")).toHaveTextContent("tenant-1");
    await user.click(screen.getByRole("button", { name: "Switch company" }));
    expect(await screen.findByRole("dialog", { name: "Switch company" })).toBeVisible();
    // Memberships render by name and slug, not raw UUIDs.
    expect(await screen.findByRole("radio", { name: /Acme.*acme/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Globex.*globex/ })).toBeInTheDocument();
    expect(screen.queryByPlaceholderText("Tenant UUID")).toBeNull();
    await user.click(screen.getByRole("radio", { name: /Globex.*globex/ }));
    await user.click(screen.getByRole("button", { name: /^Switch$/ }));

    await waitFor(() => expect(switches).toEqual(["tenant-2"]));
    await waitFor(() => expect(sidecar.callsTo("token")).toHaveLength(1));
    // The refreshed session carries the new tenant claim into the store.
    await waitFor(() =>
      expect(screen.getByLabelText("Active company")).toHaveTextContent("tenant-2"),
    );
    expect(useUiStore.getState().toasts.length).toBe(before + 1);
    expect(useUiStore.getState().toasts.at(-1)?.title).toBe("Company switched");
  });

  it("says so when there is only one membership", async () => {
    const user = userEvent.setup();
    server.resetHandlers();
    server.use(
      ...sidecar.handlers(),
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        tenants: [{ id: "tenant-1", name: "Acme", slug: "acme", current: true }],
      }),
    );
    renderWithProviders(<Switcher />);

    await user.click(screen.getByRole("button", { name: "Switch company" }));
    expect(await screen.findByRole("dialog", { name: "Switch company" })).toBeVisible();
    expect(await screen.findByText("This is your only company.")).toBeInTheDocument();
  });

  it("closes the dialog on Escape", async () => {
    const user = userEvent.setup();
    renderWithProviders(<Switcher />);

    await user.click(screen.getByRole("button", { name: "Switch company" }));
    expect(await screen.findByRole("dialog", { name: "Switch company" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Switch company" })).toBeNull(),
    );
  });

  it("keeps the session on a 403 and explains the failure", async () => {
    const user = userEvent.setup();
    // First match wins: the override goes before the fake backend.
    server.resetHandlers();
    server.use(
      ...sidecar.handlers(),
      http.post("/api/v1/session/switch-tenant", () => {
        return HttpResponse.json(
          { title: "Not a member of the requested tenant" },
          { status: 403 },
        );
      }),
      ...fakeBackend(ENTITY, { meta: customerMeta }),
    );
    renderWithProviders(<Switcher />);

    await user.click(screen.getByRole("button", { name: "Switch company" }));
    expect(await screen.findByRole("dialog", { name: "Switch company" })).toBeVisible();
    await user.click(await screen.findByRole("radio", { name: /Globex.*globex/ }));
    await user.click(screen.getByRole("button", { name: /^Switch$/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Not a member of the requested tenant",
    );
    expect(sidecar.callsTo("token")).toHaveLength(0);
    expect(screen.getByLabelText("Active company")).toHaveTextContent("tenant-1");
  });
});
