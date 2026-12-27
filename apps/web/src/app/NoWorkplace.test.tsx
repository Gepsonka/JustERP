/** Signed in and unable to work: a suspended tenant, or none at all (#397). */
import { useSessionStore } from "@justerp/engine";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { AppRoutes } from "../App.js";
import { customerFormView, customerMeta, customerRecords } from "../test/fixtures.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { getApi } from "./api.js";
import { AuthProvider } from "./auth.js";
import { endSession, refreshAccessToken, refreshSessionAfterSwitch } from "./session.js";

const ENTITY = "test.Customer";
const RECORD = `/api/v1/resource/${ENTITY}/rec-1`;
const SUSPENDED = "This company is suspended";
const NO_TENANT = "You have no access to a company";
const ACME = { id: "tenant-1", name: "Acme", slug: "acme" };
const BETA = { id: "tenant-2", name: "Beta", slug: "beta" };

let sidecar: FakeAuthSidecar;
let switched: string[];

/** What the API says: the tenants it refuses, and who was put out of where. */
let suspended: Set<string>;
let left: string | null;

function refusal(): Response {
  return HttpResponse.json(
    { type: "tenant_suspended", title: "Company suspended", status: 403, detail: "Suspended." },
    { status: 403 },
  );
}

beforeEach(() => {
  sidecar = new FakeAuthSidecar({ signedIn: true });
  switched = [];
  suspended = new Set();
  left = null;
  server.use(
    ...sidecar.handlers(),
    http.get("/api/v1/me", () => {
      const tenantId = sidecar.account.tenantId ?? "";
      if (suspended.has(tenantId)) return refusal();
      return HttpResponse.json({
        user_id: "user-1",
        tenant_id: tenantId,
        roles: ["Sales User"],
        left_tenant: left,
      });
    }),
    http.get("/api/v1/session/tenants", () =>
      HttpResponse.json(
        [ACME, BETA].map((tenant) => ({
          ...tenant,
          current: tenant.id === sidecar.account.tenantId,
          status: suspended.has(tenant.id) ? "suspended" : "active",
        })),
      ),
    ),
    http.post("/api/v1/session/switch-tenant", async ({ request }) => {
      const { tenant_id: id } = (await request.json()) as { tenant_id: string };
      switched.push(id);
      sidecar.account.tenantId = id;
      left = null;
      return new HttpResponse(null, { status: 204 });
    }),
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      records: customerRecords,
    }),
  );
});

afterEach(() => act(endSession));

function open(route = `/app/${ENTITY}/rec-1`): ReturnType<typeof userEvent.setup> {
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
    </AuthProvider>,
    { route, signedIn: false },
  );
  return userEvent.setup();
}

const nameField = (): Promise<HTMLElement> =>
  screen.findByRole("textbox", { name: /Customer name/ });

describe("a suspended tenant", () => {
  it("shows its page instead of the app, and keeps the session", async () => {
    suspended.add(ACME.id);
    open();
    expect(await screen.findByRole("heading", { name: SUSPENDED })).toBeVisible();
    expect(await screen.findByText("Acme")).toBeVisible();
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
    expect(sidecar.callsTo("sign-out")).toEqual([]);
  });

  it("shows its page after signing in, not an error on the form", async () => {
    sidecar.signedIn = false;
    suspended.add(ACME.id);
    const user = open();
    await user.type(await screen.findByLabelText("Email"), "test@example.com");
    await user.type(screen.getByLabelText("Password"), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: SUSPENDED })).toBeVisible();
  });

  it("lets one switch to another tenant", async () => {
    suspended.add(ACME.id);
    const user = open("/");
    await user.click(await screen.findByRole("button", { name: "Switch tenant" }));
    expect(await screen.findByRole("radio", { name: /Acme/ })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Switch" }));
    await waitFor(() => expect(useSessionStore.getState().tenantId).toBe(BETA.id));
    expect(switched).toEqual([BETA.id]);
    expect(await screen.findByRole("button", { name: /Switch tenant Beta/ })).toBeVisible();
    expect(screen.queryByRole("heading", { name: SUSPENDED })).not.toBeInTheDocument();
  });

  it("offers no switch when every other tenant is suspended too", async () => {
    suspended = new Set([ACME.id, BETA.id]);
    open();
    expect(await screen.findByText("Acme")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Switch tenant" })).not.toBeInTheDocument();
  });

  it("lets one sign out", async () => {
    suspended.add(ACME.id);
    const user = open();
    await user.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  });

  it("opens again once it is reopened", async () => {
    suspended.add(ACME.id);
    const user = open();
    await screen.findByRole("heading", { name: SUSPENDED });
    suspended.clear();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await nameField()).toHaveValue("Acme");
  });

  it("does not show the app while it only looks whether it is reopened", async () => {
    suspended.add(ACME.id);
    open();
    await screen.findByRole("heading", { name: SUSPENDED });
    let answer: () => void = () => undefined;
    const asked = new Promise<void>((resolve) => {
      server.use(
        http.get("/api/v1/me", async () => {
          resolve();
          await new Promise<void>((done) => (answer = done));
          return refusal();
        }),
      );
    });
    const looking = refreshAccessToken();
    await act(() => asked);
    expect(screen.getByRole("heading", { name: SUSPENDED })).toBeVisible();
    answer();
    await act(() => looking);
  });

  it("can't be switched to", async () => {
    suspended.add(BETA.id);
    const user = open();
    await nameField();
    await user.click(await screen.findByRole("button", { name: /Switch tenant Acme/ }));
    expect(await screen.findByRole("radio", { name: /Beta.*suspended/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Switch" })).toBeDisabled();
  });

  it("takes over when any request is refused while somebody works", async () => {
    open();
    await nameField();
    suspended.add(ACME.id);
    server.use(http.get(RECORD, refusal));
    await act(async () => {
      await getApi()
        .getDocument(ENTITY, "rec-1")
        .catch(() => undefined);
    });
    expect(await screen.findByRole("heading", { name: SUSPENDED })).toBeVisible();
  });

  it("does not take over the next tenant with an answer that comes late", async () => {
    open();
    await nameField();
    let answer = (): void => undefined;
    const answered = new Promise<void>((resolve) => (answer = resolve));
    server.use(
      http.get("/api/v1/resource/test.Slow/1", async () => {
        await answered;
        return refusal();
      }),
    );
    const asked = getApi()
      .getDocument("test.Slow", "1")
      .catch((caught: unknown) => caught);
    sidecar.account.tenantId = BETA.id;
    await act(() => refreshSessionAfterSwitch());
    answer();
    expect(await act(() => asked)).toMatchObject({ type: "tenant_suspended" });
    expect(screen.queryByText(SUSPENDED)).not.toBeInTheDocument();
  });

  it("stays where it is when the tenant to switch to was suspended just now", async () => {
    server.use(http.post("/api/v1/session/switch-tenant", refusal));
    const user = open();
    await nameField();
    await user.click(await screen.findByRole("button", { name: /Switch tenant Acme/ }));
    await user.click(await screen.findByRole("radio", { name: /Beta/ }));
    await user.click(screen.getByRole("button", { name: "Switch" }));
    expect(await screen.findByText("Company suspended")).toBeVisible();
    expect(screen.queryByRole("heading", { name: SUSPENDED })).not.toBeInTheDocument();
  });

  it("keeps unsaved input on the page until it is discarded", async () => {
    const user = open();
    await user.type(await nameField(), " edited");
    suspended.add(ACME.id);
    server.use(http.patch(RECORD, refusal));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(SUSPENDED)).toBeVisible();
    expect(await nameField()).toHaveValue("Acme edited");

    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(await screen.findByRole("heading", { name: SUSPENDED })).toBeVisible();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });
});

describe("somebody without a tenant", () => {
  it("gets a page that says so, and no sign-in loop", async () => {
    sidecar.account.tenantId = null;
    const user = open();
    expect(await screen.findByRole("heading", { name: NO_TENANT })).toBeVisible();
    expect(sidecar.callsTo("sign-out")).toEqual([]);

    sidecar.account.tenantId = ACME.id;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await nameField()).toHaveValue("Acme");
  });

  it("keeps the input of somebody who was put out while typing", async () => {
    const user = open();
    await user.type(await nameField(), " edited");
    sidecar.account.tenantId = null;
    await act(() => refreshAccessToken());
    expect(await screen.findByText(NO_TENANT)).toBeVisible();
    expect(await nameField()).toHaveValue("Acme edited");
  });
});

describe("somebody put out of one tenant", () => {
  it("goes on in another, is told so once, and stays there", async () => {
    open();
    await nameField();
    sidecar.account.tenantId = BETA.id;
    left = "Acme";
    await act(() => refreshAccessToken());

    expect(
      await screen.findByText("You no longer have access to Acme. You are now working in Beta."),
    ).toBeVisible();
    expect(useSessionStore.getState().tenantId).toBe(BETA.id);
    // Stored as their choice, or the first would take them back unasked.
    expect(switched).toEqual([BETA.id]);
    await act(() => refreshAccessToken());
    expect(switched).toEqual([BETA.id]);
  });

  it("sees nothing of the first in the second", async () => {
    open();
    await nameField();
    sidecar.account.tenantId = BETA.id;
    let asked = false;
    server.use(
      http.get(RECORD, async () => {
        asked = true;
        await delay("infinite");
      }),
    );
    await act(() => refreshAccessToken());
    await waitFor(() => expect(asked).toBe(true));
    expect(screen.queryByRole("textbox", { name: /Customer name/ })).not.toBeInTheDocument();
  });
});
