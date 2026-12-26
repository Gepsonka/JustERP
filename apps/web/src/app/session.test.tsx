/** Renewing the session must not cost anybody their unsaved input (#108). */
import { useSessionStore } from "@justerp/engine";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App.js";
import { customerFormView, customerMeta, customerRecords } from "../test/fixtures.js";
import { FakeAuthSidecar, fakeJwt } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { AuthProvider } from "./auth.js";
import { getAuthClient } from "./authClient.js";
import { endSession, refreshAccessToken } from "./session.js";
import { announceSession, onSessionEvent } from "./sessionChannel.js";

const ENTITY = "test.Customer";
const RECORD = `/api/v1/resource/${ENTITY}/rec-1`;
let sidecar: FakeAuthSidecar;

beforeEach(() => {
  sidecar = new FakeAuthSidecar({ signedIn: true });
  server.use(
    ...sidecar.handlers(),
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      formView: customerFormView,
      records: customerRecords,
    }),
  );
});

afterEach(() => {
  act(endSession);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const name = (): HTMLElement => screen.getByRole("textbox", { name: /Customer name/ });

/** A record with an edit that is not saved. */
async function openEditedForm(): Promise<ReturnType<typeof userEvent.setup>> {
  const user = userEvent.setup();
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
    </AuthProvider>,
    { route: `/app/${ENTITY}/rec-1`, signedIn: false },
  );
  await user.type(await screen.findByRole("textbox", { name: /Customer name/ }), " edited");
  return user;
}

/** The API accepts only tokens issued from now on; returns what got saved. */
function refuseOldTokens(): { saved: unknown[] } {
  const saved: unknown[] = [];
  const old = useSessionStore.getState().accessToken;
  server.use(
    http.patch(RECORD, async ({ request }) => {
      if (request.headers.get("authorization") === `Bearer ${old}`) {
        return HttpResponse.json({ title: "expired" }, { status: 401 });
      }
      const body = (await request.json()) as Record<string, unknown>;
      saved.push(body.customer_name);
      return HttpResponse.json({ ...customerRecords[0], ...body, version: 3 });
    }),
  );
  return { saved };
}

describe("renewing the token", () => {
  it("leaves an open form with its input alone, also while /me is slow", async () => {
    await openEditedForm();
    const field = name();
    const before = useSessionStore.getState();
    const seen: (string | null)[] = [];
    const stop = useSessionStore.subscribe((state) => {
      seen.push(state.tenantId);
    });

    await act(() => refreshAccessToken());
    stop();

    expect(useSessionStore.getState().accessToken).not.toBe(before.accessToken);
    expect(new Set(seen)).toEqual(new Set(["tenant-1"]));
    // The same element: the form was not built again.
    expect(name()).toBe(field);
    expect(field).toHaveValue("Acme edited");
  });

  it("keeps tenant and roles when /me fails, and asks again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.use(
      http.get("/api/v1/me", () =>
        HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1", roles: ["Sales User"] }),
      ),
    );
    await openEditedForm();
    let asked = 0;
    server.use(
      http.get("/api/v1/me", () => {
        asked += 1;
        return asked === 1
          ? HttpResponse.json({}, { status: 503 })
          : HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1", roles: ["Manager"] });
      }),
    );

    await act(() => refreshAccessToken().catch(() => undefined));
    expect(useSessionStore.getState()).toMatchObject({
      tenantId: "tenant-1",
      roles: ["Sales User"],
    });
    expect(name()).toHaveValue("Acme edited");

    await act(() => vi.advanceTimersByTimeAsync(5_000));
    await waitFor(() => expect(useSessionStore.getState().roles).toEqual(["Manager"]));
  });

  it.each([
    ["the connection comes back", () => window.dispatchEvent(new Event("online"))],
    ["the tab is looked at again", () => document.dispatchEvent(new Event("visibilitychange"))],
  ])("tries again as soon as %s", async (_when, happen) => {
    await openEditedForm();
    const getUser = vi
      .spyOn(getAuthClient(), "getUser")
      .mockRejectedValueOnce(new Error("offline"));
    await act(() => refreshAccessToken().catch(() => undefined));
    const token = useSessionStore.getState().accessToken;
    getUser.mockRestore();

    act(() => {
      happen();
    });

    await waitFor(() => expect(useSessionStore.getState().accessToken).not.toBe(token));
    expect(name()).toHaveValue("Acme edited");
  });

  it("happens before a save that the API refuses, which then goes through", async () => {
    const user = await openEditedForm();
    const { saved } = refuseOldTokens();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved).toEqual(["Acme edited"]));
    expect(sidecar.callsTo("sign-out")).toEqual([]);
  });
});

describe("a session that ended by itself", () => {
  it("keeps the input, says so, and saves after signing in again in another tab", async () => {
    const user = await openEditedForm();
    const { saved } = refuseOldTokens();
    sidecar.signedIn = false;

    await user.click(screen.getByRole("button", { name: "Save" }));

    const notice = (await screen.findByText("Your session has ended")).closest("[role=alert]");
    expect(within(notice as HTMLElement).getByRole("link")).toHaveAttribute("target", "_blank");
    expect(name()).toHaveValue("Acme edited");
    expect(sidecar.callsTo("sign-out")).toEqual([]);

    sidecar.signedIn = true;
    announceSession({ type: "signed-in", userId: "user-1" });
    await waitFor(() =>
      expect(screen.queryByText("Your session has ended")).not.toBeInTheDocument(),
    );
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved).toEqual(["Acme edited"]));
  });

  it("goes to the sign-in page once the input was discarded", async () => {
    const user = await openEditedForm();
    sidecar.signedIn = false;
    await act(() => refreshAccessToken());
    expect(await screen.findByText("Your session has ended")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Discard" }));

    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  });

  it("still ends at once when the user signs out in another tab", async () => {
    await openEditedForm();
    announceSession({ type: "signed-out" });
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  });

  it("does not come back with a late answer about the user", async () => {
    await openEditedForm();
    let answer: () => void = () => undefined;
    const asked = new Promise<void>((resolve) => {
      server.use(
        http.get("/api/v1/me", async () => {
          resolve();
          await new Promise<void>((done) => (answer = done));
          return HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1" });
        }),
      );
    });
    const refresh = refreshAccessToken();
    await asked;
    act(endSession);
    answer();
    await act(() => refresh);

    expect(useSessionStore.getState().userId).toBeNull();
  });
});

describe("switching the tenant with unsaved input", () => {
  it("asks first, and goes ahead only after a yes", async () => {
    const switches: unknown[] = [];
    server.use(
      http.post("/api/v1/session/switch-tenant", async ({ request }) => {
        switches.push(await request.json());
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = await openEditedForm();
    const trySwitch = async (): Promise<void> => {
      await user.click(await screen.findByRole("button", { name: /^Switch tenant/ }));
      await user.click(await screen.findByRole("radio", { name: /Globex/ }));
      await user.click(screen.getByRole("button", { name: "Switch" }));
    };
    await trySwitch();
    expect(await screen.findByRole("alertdialog")).toHaveTextContent("Leave without saving?");
    await user.click(screen.getByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(switches).toEqual([]);
    // The switch dialog is still open in front of the form.
    expect(screen.getByLabelText(/Customer name/)).toHaveValue("Acme edited");

    await user.click(screen.getByRole("button", { name: "Switch" }));
    await user.click(await screen.findByRole("button", { name: "Leave" }));
    await waitFor(() => expect(switches).toEqual([{ tenant_id: "tenant-2" }]));
  });
});

describe("another tab", () => {
  it("that switched the tenant does not take the input here with it", async () => {
    const user = await openEditedForm();
    const token = useSessionStore.getState().accessToken;
    server.use(
      http.get("*/auth/token", () =>
        HttpResponse.json({ token: fakeJwt({ tenant_id: "tenant-2" }) }),
      ),
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-2" })),
    );

    await act(() => refreshAccessToken());

    expect(await screen.findByText("You switched to another tenant")).toBeInTheDocument();
    expect(useSessionStore.getState()).toMatchObject({ tenantId: "tenant-1", accessToken: token });
    expect(name()).toHaveValue("Acme edited");
    // Without input to protect, this tab follows.
    await user.click(screen.getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(useSessionStore.getState().tenantId).toBe("tenant-2"));
  });

  it.each(["signIn", "accessToken"] as const)(
    "that signed in at the same moment (during %s) does not leave the wrong user here",
    async (step) => {
      sidecar.signedIn = false;
      renderWithProviders(
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>,
        { route: "/login", signedIn: false },
      );
      server.use(
        http.get("/api/v1/me", async () => {
          // Slower than this tab's own announcement, which it hears as well.
          await delay(50);
          return HttpResponse.json({ user_id: sidecar.account.id, tenant_id: "tenant-1" });
        }),
      );
      const client = getAuthClient();
      const real = client[step].bind(client) as (...args: string[]) => Promise<never>;
      vi.spyOn(client, step).mockImplementationOnce(async (...args: string[]) => {
        const answer = await real(...args);
        // Bob's sign-in lands before we hear of ours, and takes the cookie.
        sidecar.account = { ...sidecar.account, id: "user-2", email: "bob@example.com" };
        const heard = new Promise<void>((resolve) => {
          const stop = onSessionEvent(() => {
            stop();
            resolve();
          });
        });
        announceSession({ type: "signed-in", userId: "user-2" });
        await heard;
        return answer;
      });
      const user = userEvent.setup();
      await waitFor(() => expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled());
      await user.type(screen.getByLabelText(/email/i), "test@example.com");
      await user.type(screen.getByLabelText(/password/i), "secret");
      await user.click(screen.getByRole("button", { name: "Sign in" }));

      await waitFor(() => expect(useSessionStore.getState().email).toBe("bob@example.com"));
      expect(useSessionStore.getState().userId).toBe("user-2");
    },
  );
});
