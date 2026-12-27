import { useSessionStore } from "@justerp/engine";
import { notifyManager, type QueryClient } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App.js";
import { companyMeta, companyRecords, customerMeta, customerRecords } from "../test/fixtures.js";
import { FakeAuthSidecar, fakeJwt } from "../test/msw/auth.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { AuthProvider } from "./auth.js";
import { getAuthClient } from "./authClient.js";
import { PENDING_SIGN_OUT_KEY } from "./pendingSignOut.js";
import { refreshAccessToken } from "./session.js";
import { announceSession, onSessionEvent, type SessionEvent } from "./sessionChannel.js";

const ENTITY = "test.Customer";
let sidecar = new FakeAuthSidecar();

beforeEach(() => {
  sidecar = new FakeAuthSidecar();
  server.use(...sidecar.handlers());
  server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
  server.use(...fakeBackend("core.Company", { meta: companyMeta, records: companyRecords }));
});

function renderAppRoutes(route: string): void {
  renderWithProviders(
    <AuthProvider>
      <AppRoutes />
    </AuthProvider>,
    { route },
  );
}

describe("auth shell", () => {
  it("redirects signed-out visitors to /login", async () => {
    renderAppRoutes("/app/test.Customer");
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
  });

  it("shows an error for bad credentials and stays on /login", async () => {
    const user = userEvent.setup();
    renderAppRoutes("/login");

    // Auth status resolves async; the form is disabled until then.
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password");
  });

  it("signs in with good credentials and lands on the list", async () => {
    const user = userEvent.setup();
    renderAppRoutes("/login");

    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Company" })).toBeVisible();
  });

  it("attaches the fresh session token to the /me handshake on sign-in", async () => {
    const seen: (string | null)[] = [];
    server.use(
      http.get("/api/v1/me", ({ request }) => {
        seen.push(request.headers.get("authorization"));
        return HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1" });
      }),
    );
    const user = userEvent.setup();
    renderAppRoutes("/login");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Company" })).toBeVisible();
    // Regression: syncSession used to call /me before the token was stored,
    // so the real backend 401d and bounced every sign-in back to /login.
    expect(seen.length).toBeGreaterThan(0);
    expect(seen.every((header) => header?.startsWith("Bearer ey") === true)).toBe(true);
    expect(sidecar.callsTo("sign-in")[0]?.body).toEqual({
      email: "test@example.com",
      password: "secret",
    });
  });

  it("tells an account without a tenant to use its invitation link", async () => {
    sidecar.account.tenantId = null;
    const user = userEvent.setup();
    renderAppRoutes("/login");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This account does not belong to any tenant yet",
    );
  });

  it("does not ask for a password while the sign-in service is away", async () => {
    sidecar.signedIn = true;
    server.use(http.get("*/auth/get-session", () => HttpResponse.error()));
    const user = userEvent.setup();
    renderWithProviders(
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>,
      { route: "/app/test.Customer", signedIn: false },
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("Service briefly unavailable");
    expect(screen.queryByLabelText(/password/i)).not.toBeInTheDocument();

    server.use(...sidecar.handlers());
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
  });

  it("says that nobody answered instead of blaming the password", async () => {
    server.use(http.post("*/auth/sign-in/email", () => new HttpResponse("", { status: 502 })));
    const user = userEvent.setup();
    renderAppRoutes("/login");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/briefly unavailable/);
  });

  it("restores an existing sidecar session on load", async () => {
    sidecar.signedIn = true;
    renderAppRoutes("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    expect(sidecar.callsTo("token").length).toBeGreaterThan(0);
  });

  it("signs out back to /login and drops the tenant favicon", async () => {
    const user = userEvent.setup();
    sidecar.signedIn = true;
    renderAppRoutes("/app/test.Customer");

    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    // Simulate a tenant favicon installed by the shell.
    const link = document.createElement("link");
    link.id = "justerp-favicon";
    link.rel = "icon";
    link.href = "blob:previous-tenant";
    document.head.appendChild(link);
    window.localStorage.setItem("justerp-tenant-theme:tenant-1", "{}");

    await user.click(screen.getByRole("button", { name: /sign out/i }));
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    expect(document.getElementById("justerp-favicon")).toBeNull();
    await waitFor(() => expect(sidecar.callsTo("sign-out")).toHaveLength(1));
    // Nothing of the user stays behind on a shared device.
    await waitFor(() =>
      expect(window.localStorage.getItem("justerp-tenant-theme:tenant-1")).toBeNull(),
    );
  });

  it("returns to the ?next= path after sign-in", async () => {
    const user = userEvent.setup();
    renderAppRoutes("/login?next=/app/test.Customer/new");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "New Customer" })).toBeVisible();
  });
});

describe("the end of a session", () => {
  function storeTraces(): void {
    window.localStorage.setItem("justerp-last-tenant", "tenant-1");
    window.localStorage.setItem("justerp-tenant-theme:tenant-1", "{}");
  }
  const traces = (): string[] =>
    Object.keys(window.localStorage).filter((key) => key.startsWith("justerp-tenant"));

  async function openList(): Promise<QueryClient> {
    sidecar.signedIn = true;
    const queryClient = testQueryClient();
    renderWithProviders(
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>,
      { route: "/app/test.Customer", queryClient },
    );
    expect(await screen.findByText("Acme", { selector: "td *" })).toBeVisible();
    storeTraces();
    return queryClient;
  }
  const records = (queryClient: QueryClient): unknown[] =>
    queryClient.getQueriesData({ queryKey: ["resource"] }).flatMap(([, data]) => data ?? []);

  it("clears this tab when another tab signs out", async () => {
    const queryClient = await openList();
    expect(records(queryClient)).not.toEqual([]);

    announceSession({ type: "signed-out" });

    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    expect(records(queryClient)).toEqual([]);
    expect(traces()).toEqual([]);
  });

  it("clears this tab when a refresh finds the session gone", async () => {
    const queryClient = await openList();
    sidecar.signedIn = false;

    await act(() => refreshAccessToken());

    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeVisible();
    expect(records(queryClient)).toEqual([]);
  });

  it("drops the previous user's screens when somebody else signs in in another tab", async () => {
    await openList();
    const form = vi.fn();
    useSessionStore.subscribe((state) => {
      form(state.userId);
    });
    sidecar.account = { ...sidecar.account, id: "user-2", email: "bob@example.com" };
    server.use(
      http.get("/api/v1/me", () => HttpResponse.json({ user_id: "user-2", tenant_id: "tenant-1" })),
    );

    announceSession({ type: "signed-in", userId: "user-2" });

    await waitFor(() => expect(useSessionStore.getState().tenantId).toBe("tenant-1"));
    await waitFor(() => expect(useSessionStore.getState().userId).toBe("user-2"));
    // Through signed-out, so that no form or list of the first user survives.
    expect(form.mock.calls.map(([userId]) => userId as unknown)[0]).toBeNull();
    expect(traces()).toEqual([]);
  });

  it("does not bring a session back with an answer that was still under way", async () => {
    await openList();
    let answer: () => void = () => undefined;
    server.use(
      http.get("*/auth/token", async () => {
        await new Promise<void>((resolve) => (answer = resolve));
        return HttpResponse.json({ token: fakeJwt({ tenant_id: "tenant-1" }) });
      }),
    );
    const refresh = refreshAccessToken();
    await waitFor(() => expect(answer).toHaveLength(0));
    announceSession({ type: "signed-out" });
    await waitFor(() => expect(useSessionStore.getState().userId).toBeNull());
    answer();
    await refresh.catch(() => undefined);

    expect(useSessionStore.getState().accessToken).toBeNull();
  });

  it("lets a sign-in win over a late answer that nobody was signed in", async () => {
    // The sidecar's client answers its questions one after the other, so the
    // late answer has to come from the client itself.
    let answerFirst: () => void = () => undefined;
    const getUser = vi
      .spyOn(getAuthClient(), "getUser")
      .mockResolvedValue(null)
      .mockReturnValueOnce(new Promise((resolve) => (answerFirst = () => resolve(null))));
    server.use(
      http.get("/api/v1/me", async () => {
        // The first question is answered while the sign-in is under way.
        answerFirst();
        await new Promise<void>((resolve) => notifyManager.schedule(resolve));
        return HttpResponse.json({ user_id: "user-1", tenant_id: "tenant-1" });
      }),
    );
    const page = (
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    );
    // Mounted twice, like strict mode does in development.
    renderWithProviders(page, { route: "/login", signedIn: false }).unmount();
    renderWithProviders(page, { route: "/login", signedIn: false });
    const user = userEvent.setup();
    await waitFor(() => expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled());
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Company" })).toBeVisible();
    expect(getUser).toHaveBeenCalledTimes(2);
    getUser.mockRestore();
  });

  it("clears what an expired session left on the device", async () => {
    storeTraces();
    renderWithProviders(
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>,
      { route: "/login", signedIn: false },
    );
    await waitFor(() => expect(traces()).toEqual([]));
  });

  it("tells the other tabs", async () => {
    const heard: SessionEvent[] = [];
    const stop = onSessionEvent((event) => heard.push(event));
    const user = userEvent.setup();
    await openList();
    await user.click(screen.getByRole("button", { name: /sign out/i }));
    await waitFor(() => expect(heard).toContainEqual({ type: "signed-out" }));

    await user.type(await screen.findByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(heard).toContainEqual({ type: "signed-in", userId: "user-1" }));
    stop();
  });
});

describe("signing out while the sign-in service is away", () => {
  const NOT_ENDED = "Your session on the server has not ended yet";
  const heading = (): Promise<HTMLElement> =>
    screen.findByRole("heading", { name: "Sign in to JustERP" });

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    sidecar.signedIn = true;
  });
  afterEach(() => {
    vi.useRealTimers();
    window.localStorage.clear();
  });

  function open(route = "/app/test.Customer"): ReturnType<typeof renderWithProviders> {
    return renderWithProviders(
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>,
      { route, signedIn: false },
    );
  }

  /** The service takes the question and never answers, or can not be reached. */
  const hang = (): Promise<never> => new Promise(() => undefined);
  const refuse = (): Response => HttpResponse.error();

  async function signOutWhileAway(answer: () => Response | Promise<Response>) {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const page = open();
    expect(await screen.findByText("Acme", { selector: "td *" })).toBeVisible();
    server.use(http.post("*/auth/sign-out", answer));
    await user.click(screen.getByRole("button", { name: /sign out/i }));
    return { user, page };
  }

  it.each([
    ["does not answer", hang],
    ["can not be reached", refuse],
  ])("clears the page at once when it %s, and says so", async (_what, answer) => {
    await signOutWhileAway(answer);
    expect(await heading()).toBeVisible();
    expect(screen.queryByText("Acme")).not.toBeInTheDocument();
    expect(screen.queryByText(NOT_ENDED)).not.toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(2_000));
    expect(screen.getByText(NOT_ENDED).closest("[role=status]")).not.toBeNull();
    // An attempt without an answer is given up, and the next one gets through.
    server.use(...sidecar.handlers());
    await act(() => vi.advanceTimersByTimeAsync(16_000));
    await waitFor(() => expect(sidecar.signedIn).toBe(false));
  });

  it("repeats it until the service has confirmed it, and says that too", async () => {
    await signOutWhileAway(refuse);
    await heading();
    await act(() => vi.advanceTimersByTimeAsync(12_000));
    expect(screen.getByText(NOT_ENDED)).toBeInTheDocument();
    expect(sidecar.signedIn).toBe(true);

    server.use(...sidecar.handlers());
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(await screen.findByText("Your session on the server has ended too.")).toBeVisible();
    expect(screen.queryByText(NOT_ENDED)).not.toBeInTheDocument();
    expect(sidecar.signedIn).toBe(false);
    await act(() => vi.advanceTimersByTimeAsync(120_000));
    expect(sidecar.callsTo("sign-out")).toHaveLength(1);
  });

  it("tries again as soon as the connection is back", async () => {
    await signOutWhileAway(refuse);
    await heading();
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    server.use(...sidecar.handlers());
    expect(sidecar.signedIn).toBe(true);
    act(() => void window.dispatchEvent(new Event("online")));
    await act(() => vi.advanceTimersByTimeAsync(500));
    expect(sidecar.signedIn).toBe(false);
  });

  it("says nothing about a sign-out that is confirmed right away", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    open();
    expect(await screen.findByText("Acme", { selector: "td *" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: /sign out/i }));
    await heading();
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.queryByText(/Your session on the server/)).not.toBeInTheDocument();
  });

  it.each(["/app/test.Customer", "/accept-invitation"])(
    "signs nobody in silently after a reload of %s, and goes on signing out",
    async (route) => {
      const { page } = await signOutWhileAway(refuse);
      await heading();
      page.unmount();
      sidecar.calls = [];
      open(route);
      await act(() => vi.advanceTimersByTimeAsync(1_000));
      expect(useSessionStore.getState().accessToken).toBeNull();
      expect(sidecar.callsTo("token")).toEqual([]);

      server.use(...sidecar.handlers());
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      await waitFor(() => expect(sidecar.signedIn).toBe(false));
    },
  );

  it("ends the old session before somebody signs in", async () => {
    const { user } = await signOutWhileAway(refuse);
    await heading();
    await user.type(screen.getByLabelText(/email/i), "test@example.com");
    await user.type(screen.getByLabelText(/password/i), "secret");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/briefly unavailable/);
    expect(sidecar.callsTo("sign-in")).toEqual([]);

    server.use(...sidecar.handlers());
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Customer" })).toBeVisible();
    expect(
      sidecar.calls.map((call) => call.path).filter((path) => path.startsWith("sign-")),
    ).toEqual(["sign-out", "sign-in"]);
    // Nothing comes after it that would end the new session.
    await act(() => vi.advanceTimersByTimeAsync(120_000));
    expect(sidecar.callsTo("sign-out")).toHaveLength(1);
    expect(useSessionStore.getState().userId).toBe("user-1");
  });

  it("is taken over by another tab, which gives the first one time", async () => {
    sidecar.signedIn = false;
    open("/login");
    await heading();
    act(() => {
      window.localStorage.setItem(PENDING_SIGN_OUT_KEY, "1");
      window.dispatchEvent(new StorageEvent("storage"));
    });
    await act(() => vi.advanceTimersByTimeAsync(4_000));
    expect(sidecar.callsTo("sign-out")).toEqual([]);
    await act(() => vi.advanceTimersByTimeAsync(1_500));
    await waitFor(() => expect(sidecar.callsTo("sign-out")).toHaveLength(1));
    expect(window.localStorage.getItem(PENDING_SIGN_OUT_KEY)).toBeNull();
  });
});

describe("afterLoginPath", () => {
  it("prefers guard state, rejects unsafe ?next=", async () => {
    const { afterLoginPath } = await import("./LoginPage.js");
    expect(afterLoginPath({ from: "/app/sales.Order" }, "/app/test.Customer")).toBe(
      "/app/sales.Order",
    );
    expect(afterLoginPath(null, "/app/test.Customer/new")).toBe("/app/test.Customer/new");
    expect(afterLoginPath(null, "https://evil.example/phish")).toBe("/app/core.Company");
    expect(afterLoginPath(null, "//evil.example/phish")).toBe("/app/core.Company");
    expect(afterLoginPath(null, null)).toBe("/app/core.Company");
  });
});
