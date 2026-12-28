/** Renewing the session must not cost anybody their unsaved input (#108). */
import { I18nProvider, useSessionStore } from "@justerp/engine";
import { useLinkLabel } from "@justerp/ui";
import { act, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App.js";
import { customerFormView, customerMeta, customerRecords } from "../test/fixtures.js";
import { FakeAuthSidecar, fakeJwt } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { noContent } from "../test/msw/noContent.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { getApi } from "./api.js";
import { AuthProvider } from "./auth.js";
import { getAuthClient, tokenPayload } from "./authClient.js";
import { endSession, refreshAccessToken, SessionMovedError } from "./session.js";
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

const INPUT_REMOVED =
  "Another user signed in. What was typed here was not saved and has been removed.";

describe("a refused save after the session changed hands", () => {
  /** Accepts only tokens for which `accepts` holds; returns the writes it carried out. */
  function strictApi(accepts: (claims: Record<string, unknown>) => boolean): unknown[] {
    const carriedOut: unknown[] = [];
    const write = async ({ request }: { request: Request }): Promise<Response> => {
      const claims = tokenPayload(request.headers.get("authorization") ?? "");
      if (!accepts(claims)) return HttpResponse.json({ title: "refused" }, { status: 401 });
      carriedOut.push(claims.tenant_id, claims.sub);
      return HttpResponse.json({ ...customerRecords[0], ...((await request.json()) as object) });
    };
    server.use(http.post(`/api/v1/resource/${ENTITY}`, write), http.patch(RECORD, write));
    return carriedOut;
  }

  it("is not repeated in another tenant, also for input the form does not count", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>,
      { route: `/app/${ENTITY}/new?customer_name=For+tenant+1`, signedIn: false },
    );
    await waitFor(async () =>
      expect(await screen.findByRole("textbox", { name: /Customer name/ })).toHaveValue(
        "For tenant 1",
      ),
    );
    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();
    const field = name();
    // The membership is withdrawn: the next token is for another tenant.
    const carriedOut = strictApi((claims) => claims.tenant_id === "tenant-2");
    sidecar.account.tenantId = "tenant-2";

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("This page belongs to another company")).toBeInTheDocument();
    expect(await screen.findByText(/^Not saved: another user/)).toBeInTheDocument();
    expect(carriedOut).toEqual([]);
    expect(name()).toBe(field);
    expect(field).toHaveValue("For tenant 1");
    expect(sidecar.callsTo("sign-out")).toEqual([]);

    // A second try, or a refresh on returning to the tab, does not get through either.
    await user.click(screen.getByRole("button", { name: "Save" }));
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await waitFor(() => expect(sidecar.callsTo("token").length).toBeGreaterThan(3));
    expect(carriedOut).toEqual([]);
    expect(name()).toBe(field);
    const reload = vi.fn();
    vi.stubGlobal("location", { reload });
    await user.click(screen.getByRole("button", { name: "Go on in the new company" }));
    vi.unstubAllGlobals();
    expect(reload).toHaveBeenCalledOnce();
  });

  it("is not repeated under another user's name", async () => {
    const user = await openEditedForm();
    const carriedOut = strictApi((claims) => claims.sub === "user-2");
    server.use(
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-2", tenant_id: "tenant-1" })),
    );
    sidecar.account = { ...sidecar.account, id: "user-2", email: "bob@example.com" };

    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(useSessionStore.getState().email).toBe("bob@example.com"));
    await waitFor(() => expect(name()).toHaveValue("Acme"));
    expect(carriedOut).toEqual([]);
    // Alice's form is gone with everything else of hers, so a message says it.
    expect(await screen.findByText(INPUT_REMOVED)).toBeInTheDocument();
    expect(screen.queryByText(/^Not saved: another user/)).not.toBeInTheDocument();
    // Bob's session is not the one the API refused.
    expect(sidecar.callsTo("sign-out")).toEqual([]);
  });

  it("does not end the other user's session when a second refusal comes meanwhile", async () => {
    await openEditedForm();
    strictApi((claims) => claims.sub === "user-2");
    const refusals: (() => void)[] = [];
    server.use(
      http.patch(RECORD, async () => {
        await new Promise<void>((resolve) => refusals.push(resolve));
        return HttpResponse.json({ title: "expired" }, { status: 401 });
      }),
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-2", tenant_id: "tenant-1" })),
    );
    const saves = [1, 2].map((version) =>
      getApi()
        .updateDocument(ENTITY, "rec-1", { version })
        .catch((caught: unknown) => caught),
    );
    await waitFor(() => expect(refusals).toHaveLength(2));
    sidecar.account = { ...sidecar.account, id: "user-2", email: "bob@example.com" };
    // The second refusal arrives while Bob's token is being fetched.
    const client = getAuthClient();
    const real = client.accessToken.bind(client);
    vi.spyOn(client, "accessToken").mockImplementationOnce(async () => {
      refusals[1]?.();
      await delay(50);
      return real();
    });
    act(() => refusals[0]?.());

    for (const save of saves) expect(await save).toBeInstanceOf(SessionMovedError);
    await waitFor(() => expect(useSessionStore.getState().email).toBe("bob@example.com"));
    expect(sidecar.callsTo("sign-out")).toEqual([]);
  });

  it("does not reuse a token that another request renewed for another tenant", async () => {
    await openEditedForm();
    const carriedOut = strictApi((claims) => claims.tenant_id === "tenant-2");
    const { accessToken: _, ...before } = useSessionStore.getState();
    const save = getApi().updateDocument(ENTITY, "rec-1", { version: 1 });
    useSessionStore.setState({
      ...before,
      tenantId: "tenant-2",
      accessToken: fakeJwt({ sub: "user-1", tenant_id: "tenant-2" }),
    });
    await expect(save).rejects.toBeInstanceOf(SessionMovedError);
    expect(carriedOut).toEqual([]);
  });

  it("never pairs one user's name with another one's token", async () => {
    await openEditedForm();
    server.use(
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-2", tenant_id: "tenant-1" })),
    );
    const client = getAuthClient();
    const real = client.accessToken.bind(client);
    vi.spyOn(client, "accessToken").mockImplementationOnce(() => {
      // Bob signs in between the answer about the user and the one with the token.
      sidecar.account = { ...sidecar.account, id: "user-2", email: "bob@example.com" };
      return real();
    });
    await act(() => refreshAccessToken());
    expect(useSessionStore.getState()).toMatchObject({
      userId: "user-2",
      email: "bob@example.com",
    });
  });
});

describe("an API that refuses every token", () => {
  beforeEach(() => vi.stubGlobal("location", { ...locationParts(), assign: vi.fn() }));
  afterEach(() => vi.unstubAllGlobals());

  function locationParts(): object {
    const { origin, href, protocol, host, pathname, search } = window.location;
    return { origin, href, protocol, host, pathname, search };
  }

  function refuse(path: string): void {
    server.use(http.all(path, () => HttpResponse.json({ title: "refused" }, { status: 401 })));
  }

  it("does not make a refresh wait for itself", async () => {
    await openEditedForm();
    refuse("/api/v1/me");
    const settled = vi.fn();
    void refreshAccessToken().then(settled, settled);
    await waitFor(() => expect(settled).toHaveBeenCalledOnce());
    expect(name()).toHaveValue("Acme edited");
  });

  it("keeps the page while it holds unsaved input", async () => {
    const user = await openEditedForm();
    refuse(RECORD);
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Your session has ended")).toBeInTheDocument();
    expect(name()).toHaveValue("Acme edited");
    expect(sidecar.callsTo("sign-out")).toEqual([]);
  });

  it("does not sign out while the sign-in service can not be reached", async () => {
    const user = await openEditedForm();
    await user.click(screen.getByRole("button", { name: "Discard" }));
    refuse(RECORD);
    vi.spyOn(getAuthClient(), "getUser").mockRejectedValue(new Error("offline"));
    await expect(getApi().updateDocument(ENTITY, "rec-1", { version: 1 })).rejects.toMatchObject({
      status: 401,
    });
    // Signing out would start right after the refusal.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(sidecar.callsTo("sign-out")).toEqual([]);
    expect(useSessionStore.getState().userId).toBe("user-1");
  });

  it("signs out when nothing speaks against it", async () => {
    const user = await openEditedForm();
    await user.click(screen.getByRole("button", { name: "Discard" }));
    refuse(RECORD);
    await expect(getApi().updateDocument(ENTITY, "rec-1", { version: 1 })).rejects.toMatchObject({
      status: 401,
    });
    await waitFor(() => expect(sidecar.callsTo("sign-out")).toHaveLength(1));
  });
});

describe("a sign-in service that does not answer", () => {
  const UNAVAILABLE = "Service briefly unavailable";

  /** Nothing listens, or the proxy or the API says that nobody can tell. */
  const OUTAGES: [string, () => Response][] = [
    ["is out of reach", () => HttpResponse.error()],
    ["is behind a proxy that can not reach it", () => new HttpResponse("", { status: 502 })],
  ];

  function takeAway(answer: () => Response): void {
    server.use(http.get("*/auth/get-session", answer), http.get("*/auth/token", answer));
  }

  it.each(OUTAGES)("ends nothing when it %s, and says so", async (_what, answer) => {
    const user = await openEditedForm();
    const before = useSessionStore.getState().accessToken;
    takeAway(answer);
    await act(() => refreshAccessToken().catch(() => undefined));

    const notice = await screen.findByText(UNAVAILABLE);
    expect(name()).toHaveValue("Acme edited");
    expect(useSessionStore.getState().accessToken).toBe(before);
    expect(sidecar.callsTo("sign-out")).toEqual([]);

    server.use(...sidecar.handlers());
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(notice).not.toBeInTheDocument());
    expect(useSessionStore.getState().accessToken).not.toBe(before);
    expect(name()).toHaveValue("Acme edited");
  });

  it("goes on saying so while the API can not check the new token either", async () => {
    await openEditedForm();
    const away = (): Response => HttpResponse.json({}, { status: 503 });
    takeAway(away);
    await act(() => refreshAccessToken().catch(() => undefined));
    expect(await screen.findByText(UNAVAILABLE)).toBeInTheDocument();

    let answer: (() => void) | undefined;
    server.use(
      ...sidecar.handlers(),
      http.get("/api/v1/me", async () => {
        await new Promise<void>((resolve) => {
          answer = resolve;
        });
        return away();
      }),
    );
    const refresh = refreshAccessToken().catch(() => undefined);
    await waitFor(() => expect(answer).toBeDefined());
    expect(screen.getByText(UNAVAILABLE)).toBeInTheDocument();
    answer?.();
    await act(() => refresh);
    expect(screen.getByText(UNAVAILABLE)).toBeInTheDocument();
  });

  it("tells whoever saves with an expired token to try again", async () => {
    const user = await openEditedForm();
    const { saved } = refuseOldTokens();
    takeAway(() => HttpResponse.error());
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText(/service is briefly unavailable\. .*try again/i),
    ).toBeInTheDocument();
    expect(name()).toHaveValue("Acme edited");
    expect(sidecar.callsTo("sign-out")).toEqual([]);

    server.use(...sidecar.handlers());
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved).toEqual(["Acme edited"]));
  });

  it("keeps the input when a save is answered with 503", async () => {
    const user = await openEditedForm();
    const title = "Service briefly unavailable";
    server.use(
      http.patch(RECORD, () =>
        HttpResponse.json({ type: "service_unavailable", title, status: 503 }, { status: 503 }),
      ),
    );
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect((await screen.findAllByText(new RegExp(title))).length).toBeGreaterThan(0);
    expect(name()).toHaveValue("Acme edited");
    expect(sidecar.callsTo("sign-out")).toEqual([]);
  });

  describe("and then refuses, because the access was withdrawn meanwhile", () => {
    const assign = vi.fn();
    beforeEach(() => {
      const { origin, href, protocol, host, pathname, search } = window.location;
      assign.mockReset();
      vi.stubGlobal("location", { origin, href, protocol, host, pathname, search, assign });
    });
    afterEach(() => vi.unstubAllGlobals());

    /** The sign-in service still knows the person; the API refuses every token. */
    function comeBackRefusing(): void {
      const refused = (): Response => HttpResponse.json({ title: "refused" }, { status: 401 });
      server.use(
        ...sidecar.handlers(),
        http.get("/api/v1/me", refused),
        http.all("/api/v1/resource/*", refused),
      );
    }

    it("signs out and takes the record away when nothing was typed", async () => {
      const user = await openEditedForm();
      await user.click(screen.getByRole("button", { name: "Discard" }));
      takeAway(() => HttpResponse.error());
      await act(() => refreshAccessToken().catch(() => undefined));
      expect(await screen.findByText(UNAVAILABLE)).toBeInTheDocument();

      comeBackRefusing();
      await act(() => refreshAccessToken().catch(() => undefined));

      await waitFor(() => expect(sidecar.callsTo("sign-out")).toHaveLength(1));
      await waitFor(() => expect(useSessionStore.getState().userId).toBeNull());
      expect(screen.queryByRole("textbox", { name: /Customer name/ })).not.toBeInTheDocument();
      expect(screen.queryByText(UNAVAILABLE)).not.toBeInTheDocument();
    });

    it("keeps what was typed, and says that the session has ended", async () => {
      await openEditedForm();
      takeAway(() => HttpResponse.error());
      await act(() => refreshAccessToken().catch(() => undefined));
      expect(await screen.findByText(UNAVAILABLE)).toBeInTheDocument();

      comeBackRefusing();
      await act(() => refreshAccessToken().catch(() => undefined));

      expect(await screen.findByText("Your session has ended")).toBeInTheDocument();
      expect(screen.queryByText(UNAVAILABLE)).not.toBeInTheDocument();
      expect(name()).toHaveValue("Acme edited");
      expect(sidecar.callsTo("sign-out")).toEqual([]);
    });

    it("goes to the sign-in page in a tab that was opened during the outage", async () => {
      sidecar.signedIn = true;
      takeAway(() => HttpResponse.error());
      renderWithProviders(
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>,
        { route: `/app/${ENTITY}/rec-1`, signedIn: false },
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(UNAVAILABLE);

      comeBackRefusing();
      await userEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
      await waitFor(() => expect(sidecar.callsTo("sign-out")).toHaveLength(1));
    });
  });

  it("is no longer called away once the API refuses for another reason", async () => {
    await openEditedForm();
    takeAway(() => HttpResponse.error());
    await act(() => refreshAccessToken().catch(() => undefined));
    expect(await screen.findByText(UNAVAILABLE)).toBeInTheDocument();
    server.use(
      ...sidecar.handlers(),
      http.get("/api/v1/me", () => HttpResponse.json({ title: "suspended" }, { status: 403 })),
    );
    await act(() => refreshAccessToken().catch(() => undefined));
    expect(screen.queryByText(UNAVAILABLE)).not.toBeInTheDocument();
    expect(name()).toHaveValue("Acme edited");
  });

  it("says so also after the input was discarded, without asking at once", async () => {
    const user = await openEditedForm();
    takeAway(() => HttpResponse.error());
    await act(() => refreshAccessToken().catch(() => undefined));
    expect(await screen.findByText(UNAVAILABLE)).toBeInTheDocument();
    const getUser = vi.spyOn(getAuthClient(), "getUser");

    await user.click(screen.getByRole("button", { name: "Discard" }));

    await waitFor(() => expect(name()).toHaveValue("Acme"));
    expect(screen.getByText(UNAVAILABLE)).toBeInTheDocument();
    expect(getUser).not.toHaveBeenCalled();
  });

  it("concerns nobody who signed out before it failed to answer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await openEditedForm();
    let fail: ((reason: Error) => void) | undefined;
    const getUser = vi
      .spyOn(getAuthClient(), "getUser")
      .mockReturnValue(new Promise((_resolve, reject) => (fail = reject)));
    const refresh = refreshAccessToken().catch(() => undefined);
    act(endSession);
    fail?.(new TypeError("Failed to fetch"));
    await act(() => refresh);
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    // Nobody is asked about a session that is over.
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(getUser).toHaveBeenCalledOnce();
  });

  it("shows that a new attempt is under way", async () => {
    const user = await openEditedForm();
    takeAway(() => HttpResponse.error());
    await act(() => refreshAccessToken().catch(() => undefined));
    const button = await screen.findByRole("button", { name: "Try again" });
    const getUser = vi.spyOn(getAuthClient(), "getUser");

    await user.click(button);
    expect(button).toHaveTextContent("Trying…");
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveFocus();
    // Inside the alert, so that the new text is read out.
    expect(button.closest("[role=alert]")).not.toBeNull();
    await user.click(button);
    await waitFor(() => expect(button).toHaveTextContent("Try again"));
    expect(getUser).toHaveBeenCalledOnce();
  });

  it("does not hide that the session is over", async () => {
    await openEditedForm();
    sidecar.signedIn = false;
    await act(() => refreshAccessToken().catch(() => undefined));
    expect(await screen.findByText("Your session has ended")).toBeInTheDocument();
    takeAway(() => HttpResponse.error());
    await act(() => refreshAccessToken().catch(() => undefined));
    expect(screen.getByText("Your session has ended")).toBeInTheDocument();
  });
});

describe("switching the tenant with unsaved input", () => {
  it("asks first, and goes ahead only after a yes", async () => {
    const switches: unknown[] = [];
    server.use(
      http.post("/api/v1/session/switch-tenant", async ({ request }) => {
        switches.push(await request.json());
        return noContent();
      }),
    );
    const user = await openEditedForm();
    const trySwitch = async (): Promise<void> => {
      await user.click(await screen.findByRole("button", { name: /^Switch company/ }));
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
  it("in which somebody else signed in takes the input, and a message that stays says so", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await openEditedForm();
    server.use(
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-2", tenant_id: "tenant-1" })),
    );
    sidecar.account = { ...sidecar.account, id: "user-2", email: "bob@example.com" };
    act(() => announceSession({ type: "signed-in", userId: "user-2" }));

    expect(await screen.findByText(INPUT_REMOVED)).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(screen.getByText(INPUT_REMOVED)).toBeInTheDocument();
    vi.useRealTimers();
    await userEvent.setup().click(screen.getByRole("button", { name: "Close message" }));
    await waitFor(() => expect(screen.queryByText(INPUT_REMOVED)).not.toBeInTheDocument());
  });

  it("that switched the tenant leaves nothing of the old one to look at", async () => {
    const queryClient = testQueryClient();
    renderWithProviders(
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>,
      { route: `/app/${ENTITY}/rec-1`, signedIn: false, queryClient },
    );
    expect(await screen.findByRole("textbox", { name: /Customer name/ })).toHaveValue("Acme");
    server.use(
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-2" })),
      http.get(RECORD, async () => {
        await delay("infinite");
        return HttpResponse.json(null);
      }),
      http.get(`${RECORD}/rights`, () => HttpResponse.json({ title: "x" }, { status: 404 })),
    );
    const title = (loaded: string) =>
      renderHook(() => useLinkLabel("customer-1", () => Promise.resolve(loaded)), {
        wrapper: I18nProvider,
      }).result;
    const seen = title("Old tenant's customer");
    await waitFor(() => expect(seen.current).toBe("Old tenant's customer"));
    sidecar.account.tenantId = "tenant-2";

    await act(() => refreshAccessToken());

    await waitFor(() => expect(useSessionStore.getState().tenantId).toBe("tenant-2"));
    expect(title("Not available").current).toBe("…");
    const cached = queryClient.getQueriesData({}).filter(([, data]) => data !== undefined);
    expect(JSON.stringify(cached)).not.toContain("rec-1");
    expect(screen.queryByDisplayValue("Acme")).not.toBeInTheDocument();
  });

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

    expect(await screen.findByText("This page belongs to another company")).toBeInTheDocument();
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
