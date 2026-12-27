import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeAuthSidecar, fakeJwt } from "../test/msw/auth.js";
import { server } from "../test/msw/server.js";
import { getAuthClient, tokenExpiry, tokenPayload, tokenTenant } from "./authClient.js";
import { isSignOutPending, PENDING_SIGN_OUT_KEY, setSignOutPending } from "./pendingSignOut.js";
import { isUnanswered } from "./session.js";

describe("access token helpers", () => {
  it("reads the payload, expiry and tenant of a token", () => {
    const token = fakeJwt({ exp: 2_000_000_000, tenant_id: "tenant-1", email: "a@example.com" });
    expect(tokenPayload(token)).toMatchObject({ tenant_id: "tenant-1", email: "a@example.com" });
    expect(tokenExpiry(token)).toBe(2_000_000_000_000);
    expect(tokenTenant(token)).toBe("tenant-1");
  });

  it("treats a token without tenant_id as tenantless", () => {
    expect(tokenTenant(fakeJwt({ roles: [] }))).toBeNull();
  });

  it("falls back for unreadable tokens", () => {
    expect(tokenPayload("not-a-jwt")).toEqual({});
    expect(tokenExpiry("not-a-jwt")).toBeGreaterThan(Date.now());
    expect(tokenTenant("not-a-jwt")).toBeNull();
  });
});

describe("a sign-out that the service has not confirmed", () => {
  let sidecar: FakeAuthSidecar;
  beforeEach(() => {
    sidecar = new FakeAuthSidecar({ signedIn: true });
    server.use(...sidecar.handlers());
  });
  afterEach(() => {
    vi.restoreAllMocks();
    setSignOutPending(false);
    vi.useRealTimers();
  });
  const paths = (): string[] => sidecar.calls.map((call) => call.path);

  it("stays pending after an error, and is over with the confirmation", async () => {
    server.use(http.post("*/auth/sign-out", () => new HttpResponse("", { status: 502 })));
    await expect(getAuthClient().signOut()).rejects.toMatchObject({ status: 502 });
    expect(isSignOutPending()).toBe(true);
    server.use(...sidecar.handlers());
    await getAuthClient().signOut();
    expect(isSignOutPending()).toBe(false);
  });

  it("is given up after ten seconds, as a service that does not answer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.use(http.post("*/auth/sign-out", () => new Promise<never>(() => undefined)));
    const failure = getAuthClient()
      .signOut()
      .catch((caught: unknown) => caught);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(isUnanswered(await failure)).toBe(true);
    expect(isSignOutPending()).toBe(true);
  });

  it("is dropped here when another tab got the confirmation, with its late answer", async () => {
    let asked: Request | undefined;
    server.use(
      http.post("*/auth/sign-out", ({ request }) => {
        asked = request;
        return new Promise<never>(() => undefined);
      }),
    );
    const ending = getAuthClient().signOut();
    await vi.waitFor(() => expect(asked).toBeDefined());
    expect(asked?.signal.aborted).toBe(false);
    window.localStorage.removeItem(PENDING_SIGN_OUT_KEY);
    window.dispatchEvent(new StorageEvent("storage", { key: PENDING_SIGN_OUT_KEY }));
    await ending;
    expect(asked?.signal.aborted).toBe(true);
    expect(isSignOutPending()).toBe(false);
  });

  it.each([
    ["full", ["setItem"]],
    ["blocked", ["setItem", "getItem", "removeItem"]],
  ] as const)("is sent, and stays pending, with a %s storage", async (_, broken) => {
    for (const method of broken) {
      vi.spyOn(Storage.prototype, method).mockImplementation(() => {
        throw new DOMException("no", "QuotaExceededError");
      });
    }
    server.use(http.post("*/auth/sign-out", () => new HttpResponse("", { status: 502 })));
    await expect(getAuthClient().signOut()).rejects.toMatchObject({ status: 502 });
    expect(isSignOutPending()).toBe(true);
    expect(await getAuthClient().getUser()).toBeNull();
    server.use(...sidecar.handlers());
    await getAuthClient().signOut();
    expect(paths()).toEqual(["sign-out"]);
    expect(isSignOutPending()).toBe(false);
  });

  it("means that nobody is signed in, without asking", async () => {
    setSignOutPending(true);
    expect(await getAuthClient().getUser()).toBeNull();
    expect(paths()).toEqual([]);
  });

  it("counts too when it happened while the service was asked", async () => {
    let answer: (() => void) | undefined;
    server.use(
      http.get("*/auth/get-session", async () => {
        await new Promise<void>((resolve) => (answer = resolve));
      }),
    );
    const user = getAuthClient().getUser();
    await vi.waitFor(() => expect(answer).toBeDefined());
    setSignOutPending(true);
    answer?.();
    expect(await user).toBeNull();
  });

  it("comes before an invitation signs somebody else in", async () => {
    sidecar.invitationTokens.add("invited");
    setSignOutPending(true);
    await getAuthClient().acceptInvitation("invited", "a new password");
    expect(paths()).toEqual(["sign-out", "invitation-set-password"]);
    expect(isSignOutPending()).toBe(false);
  });
});
