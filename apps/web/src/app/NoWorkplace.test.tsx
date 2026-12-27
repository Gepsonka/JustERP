/** Signed in and unable to work: a suspended tenant, or none at all (#397). */
import { useSessionStore } from "@justerp/engine";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App.js";
import { customerFormView, customerMeta, customerRecords } from "../test/fixtures.js";
import { FakeAuthSidecar } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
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
let roles: string[];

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
  roles = ["Sales User"];
  server.use(
    ...sidecar.handlers(),
    http.get("/api/v1/me", () => {
      const tenantId = sidecar.account.tenantId ?? "";
      if (suspended.has(tenantId)) return refusal();
      return HttpResponse.json({
        user_id: "user-1",
        tenant_id: tenantId,
        roles,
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

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  act(endSession);
});

function open(
  route = `/app/${ENTITY}/rec-1`,
  queryClient = testQueryClient(),
): ReturnType<typeof userEvent.setup> {
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
    </AuthProvider>,
    { route, signedIn: false, queryClient },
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
    await user.click(await screen.findByRole("button", { name: "Switch company" }));
    expect(await screen.findByRole("radio", { name: /Acme/ })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Switch" }));
    await waitFor(() => expect(useSessionStore.getState().tenantId).toBe(BETA.id));
    expect(switched).toEqual([BETA.id]);
    expect(await screen.findByRole("button", { name: /Switch company Beta/ })).toBeVisible();
    expect(screen.queryByRole("heading", { name: SUSPENDED })).not.toBeInTheDocument();
  });

  it("offers no switch when every other tenant is suspended too", async () => {
    suspended = new Set([ACME.id, BETA.id]);
    open();
    expect(await screen.findByText("Acme")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Switch company" })).not.toBeInTheDocument();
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
    await user.click(await screen.findByRole("button", { name: /Switch company Acme/ }));
    expect(await screen.findByRole("radio", { name: /Beta.*suspended/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Switch" })).toBeDisabled();
  });

  it("covers the page that is open, and gives it back as it was", async () => {
    const user = open();
    const field = await nameField();
    await user.type(
      await screen.findByRole("textbox", { name: "Write a comment" }),
      "Call them back",
    );
    const comment = screen.getByRole("textbox", { name: "Write a comment" });
    suspended.add(ACME.id);
    server.use(http.get(RECORD, () => (suspended.has(ACME.id) ? refusal() : undefined)));
    const asked = getApi().getDocument(ENTITY, "rec-1");

    const heading = await screen.findByRole("heading", { name: SUSPENDED });
    // A screen reader hears what happened, and nothing of the page below.
    await waitFor(() => expect(heading).toHaveFocus());
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await user.keyboard("{Control>}k{/Control}{Escape}");
    expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument();
    expect(heading).toBeVisible();

    suspended.clear();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(heading).not.toBeInTheDocument());
    expect(screen.getByRole("textbox", { name: "Write a comment" })).toBe(comment);
    expect(comment).toHaveValue("Call them back");
    await waitFor(() => expect(comment).toHaveFocus());
    expect(field).toBeInTheDocument();
    // What was only to be read waited, and got its answer.
    expect(await asked).toMatchObject({ id: "rec-1" });
  });

  it("covers a dialog too, whose list could not be loaded again", async () => {
    roles = ["Tenant Admin"];
    server.use(
      http.get("/api/v1/users", () =>
        suspended.has(ACME.id) ? refusal() : HttpResponse.json({ users: [], total: 0 }),
      ),
      http.get("/api/v1/users/assignables", () =>
        HttpResponse.json({ roles: [], role_profiles: [], module_profiles: [] }),
      ),
      http.get("/api/v1/invitations", () => HttpResponse.json({ invitations: [], total: 0 })),
    );
    const queryClient = testQueryClient();
    const user = open("/app/admin/users", queryClient);
    await user.click(await screen.findByRole("button", { name: "Invite user" }));
    await user.type(await screen.findByLabelText("Email"), "new@example.com");
    suspended.add(ACME.id);
    act(() => void queryClient.refetchQueries({ queryKey: ["users"] }));
    expect(await screen.findByRole("heading", { name: SUSPENDED })).toBeVisible();
    expect(screen.queryByRole("textbox", { name: "Email" })).not.toBeInTheDocument();

    suspended.clear();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(SUSPENDED)).not.toBeInTheDocument());
    expect(screen.getByLabelText("Email")).toHaveValue("new@example.com");
  });

  it("keeps the list of finished files, and downloads one once it is reopened", async () => {
    const file = {
      module: "sheets",
      id: "f1",
      made_at: "2026-05-04T12:00:00Z",
      kind: "Report",
      state: "ready",
      entity_key: null,
      record_type: null,
      document_id: null,
      name: "May sales",
      format: "csv",
      available_until: "2026-05-11T12:00:00Z",
      problem: null,
      note: null,
      repeatable: true,
    };
    const whileOpen = (answer: () => Response) => (): Response =>
      suspended.has(ACME.id) ? refusal() : answer();
    server.use(
      http.get(
        "/api/v1/my-files",
        whileOpen(() => HttpResponse.json({ items: [file], next_cursor: null, incomplete: false })),
      ),
      http.get(
        "/api/v1/my-files/sheets/f1/download",
        whileOpen(() => HttpResponse.json({ url: "https://files.test/f1.csv" })),
      ),
      http.post("/api/v1/my-files/sheets/f1/repeat", refusal),
    );
    const saved = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved(this.href);
    });
    const user = open("/app/files");
    const download = await screen.findByRole("button", { name: /^Download: May sales/ });
    const again = screen.getByRole("button", { name: /^Export again: May sales/ });
    suspended.add(ACME.id);
    await user.click(download);
    await screen.findByRole("heading", { name: SUSPENDED });
    expect(saved).not.toHaveBeenCalled();
    suspended.clear();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(saved.mock.calls).toEqual([["https://files.test/f1.csv"]]));
    expect(screen.getByText("May sales")).toBeVisible();

    suspended.add(ACME.id);
    await user.click(again);
    await screen.findByRole("heading", { name: SUSPENDED });
    suspended.clear();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(/suspended/i)).not.toBeInTheDocument());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("looks again by itself after a minute, however often the page asks", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open();
    await nameField();
    suspended.add(ACME.id);
    server.use(http.post("/api/v1/test/ping", refusal));
    const ping = () => getApi().sendModuleRequest("/api/v1/test/ping", { method: "POST" });
    await act(ping);
    await screen.findByRole("heading", { name: SUSPENDED });
    await act(() => vi.advanceTimersByTimeAsync(40_000));
    await act(ping);
    suspended.clear();
    await act(() => vi.advanceTimersByTimeAsync(21_000));
    await waitFor(() => expect(screen.queryByText(SUSPENDED)).not.toBeInTheDocument());
  });

  it("offers a switch once another tenant is reopened", async () => {
    suspended = new Set([ACME.id, BETA.id]);
    const user = open();
    await screen.findByText("Acme");
    suspended.delete(BETA.id);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Switch company" })).toBeVisible();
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
    await user.click(await screen.findByRole("button", { name: /Switch company Acme/ }));
    await user.click(await screen.findByRole("radio", { name: /Beta/ }));
    suspended.add(BETA.id);
    await user.click(screen.getByRole("button", { name: "Switch" }));
    expect(await screen.findByText("Company suspended")).toBeVisible();
    // The list knows it now, too.
    expect(await screen.findByRole("radio", { name: /Beta.*suspended/ })).toBeDisabled();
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
    expect(screen.getAllByText(/suspended/i)).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Try again" })).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(await screen.findByRole("heading", { name: SUSPENDED })).toBeVisible();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("leaves no message behind once it is reopened", async () => {
    const user = open();
    await user.type(await nameField(), " edited");
    suspended.add(ACME.id);
    server.use(http.patch(RECORD, refusal));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText(SUSPENDED);
    suspended.clear();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(/suspended/i)).not.toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(await nameField()).toHaveValue("Acme edited");
  });
});

describe("somebody without a tenant", () => {
  it("gets that page after signing in, too", async () => {
    sidecar.signedIn = false;
    sidecar.account.tenantId = null;
    const user = open("/login");
    await user.type(await screen.findByLabelText("Email"), "test@example.com");
    await user.type(screen.getByLabelText("Password"), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    const heading = await screen.findByRole("heading", { name: NO_TENANT });
    expect(heading).toHaveFocus();
  });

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

  it("is told that nothing was sent when the old token is refused", async () => {
    const user = open();
    await user.type(await nameField(), " edited");
    sidecar.account.tenantId = null;
    await act(() => refreshAccessToken());
    server.use(http.patch(RECORD, () => HttpResponse.json({ title: "expired" }, { status: 401 })));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/^Not saved: /)).toBeVisible();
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
      await screen.findByText("You no longer have access to Acme and now work in Beta"),
    ).toBeVisible();
    // Until it is closed: they may be looking elsewhere at the moment.
    expect(screen.getByRole("button", { name: "Close message" })).toBeVisible();
    expect(useSessionStore.getState().tenantId).toBe(BETA.id);
    // Stored as their choice, or the first would take them back unasked.
    expect(switched).toEqual([BETA.id]);
    await act(() => refreshAccessToken());
    expect(switched).toEqual([BETA.id]);
  });

  it.each([
    ["still a member", true, "Switch back in another tab"],
    ["put out", false, "You no longer have access to the company"],
  ])("gets advice for the page kept from the first that helps (%s)", async (_, member, advice) => {
    const user = open();
    await user.type(await nameField(), " edited");
    sidecar.account.tenantId = BETA.id;
    if (!member) {
      server.use(
        http.get("/api/v1/session/tenants", () =>
          HttpResponse.json([{ ...BETA, current: false, status: "active" }]),
        ),
      );
    }
    await act(() => refreshAccessToken());
    expect(await screen.findByText(new RegExp(advice))).toBeVisible();
    expect(screen.queryAllByText(/Switch back/)).toHaveLength(member ? 1 : 0);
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
