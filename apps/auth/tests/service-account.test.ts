/**
 * Sign-in for service accounts: a secret becomes a short-lived token with the
 * engine's claims; every refusal looks the same and attempts are limited.
 */
import { createHash } from "node:crypto";
import { createLocalJWKSet, jwtVerify, type JSONWebKeySet } from "jose";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ClaimsUnavailableError, engineServiceAccounts } from "../src/auth.ts";
import type { ServiceAccountResolver } from "../src/service-account.ts";
import { INTERNAL_SECRET, memoryAuth, PUBLIC_URL, publicCall, testSettings } from "./helpers.ts";

const ACCOUNT = "6f1c2a4e-8b3d-4c5e-9f60-1a2b3c4d5e6f";
const IDENTITY = "aa1c2a4e-8b3d-4c5e-9f60-1a2b3c4d5e6f";
const SECRET = "jerp_sa_the-right-secret";
const CLAIMS = {
  tenant_id: "0b9d6f3a-4c2e-4a51-8e7f-2d3c4b5a6e7f",
  principal_type: "service",
  secret_id: "bb1c2a4e-8b3d-4c5e-9f60-1a2b3c4d5e6f",
  platform_admin: false,
};
const PATH = "/service-account/token";

function sha256(text: string): string {
  return createHash("sha256").update(text).digest("hex");
}

/** An engine that knows one account and one secret. */
const engine: ServiceAccountResolver = async (accountId, secretHash) =>
  accountId === ACCOUNT && secretHash === sha256(SECRET)
    ? { subject: IDENTITY, claims: CLAIMS }
    : null;

function target(serviceAccounts: ServiceAccountResolver = engine, limit = "30") {
  return memoryAuth({
    serviceAccounts,
    settings: testSettings({ AUTH_SERVICE_TOKEN_RATE_LIMIT: limit }),
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("POST /auth/service-account/token", () => {
  it("answers the right secret with a token of 15 minutes", async () => {
    const { auth, settings } = target();
    const response = await publicCall(auth, PATH, {
      body: { client_id: ACCOUNT, client_secret: SECRET },
    });
    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(response.headers.getSetCookie()).toEqual([]);
    const body = (await response.json()) as Record<string, unknown>;
    expect(body).toMatchObject({ token_type: "Bearer", expires_in: 900 });

    const jwks = (await (await publicCall(auth, "/jwks")).json()) as JSONWebKeySet;
    const { payload } = await jwtVerify(String(body.access_token), createLocalJWKSet(jwks), {
      issuer: settings.jwtIssuer,
      audience: settings.jwtAudience,
    });
    expect(payload).toMatchObject({ ...CLAIMS, sub: IDENTITY });
    expect((payload.exp ?? 0) - (payload.iat ?? 0)).toBe(900);
    expect(payload).not.toHaveProperty("roles");
    expect(payload).not.toHaveProperty("email");
  });

  it("takes a form as well, like other OAuth clients send it", async () => {
    const { auth } = target();
    const response = await auth.handler(
      new Request(`${PUBLIC_URL}/auth${PATH}`, {
        method: "POST",
        body: new URLSearchParams({
          grant_type: "client_credentials",
          client_id: ACCOUNT,
          client_secret: SECRET,
        }),
      }),
    );
    expect(response.status).toBe(200);
  });

  it("refuses everything else with the same answer", async () => {
    const attempts: unknown[] = [
      { client_id: ACCOUNT, client_secret: "wrong" },
      { client_id: IDENTITY, client_secret: SECRET },
      { client_id: "not-an-id", client_secret: SECRET },
      { client_id: ACCOUNT },
      { client_id: ACCOUNT, client_secret: "x".repeat(5000) },
      { client_id: { not: "text" }, client_secret: SECRET },
    ];
    const answers = await Promise.all(
      attempts.map(async (body) => {
        const response = await publicCall(target().auth, PATH, { body });
        return { status: response.status, text: await response.text() };
      }),
    );
    expect(answers[0]?.status).toBe(401);
    expect(JSON.parse(answers[0]?.text ?? "")).toMatchObject({ error: "invalid_client" });
    for (const answer of answers) expect(answer).toEqual(answers[0]);
  });

  describe("counts attempts", () => {
    const OTHER = { client_id: IDENTITY, client_secret: "another-secret" };
    const MINE = { client_id: ACCOUNT, client_secret: SECRET };
    const WRONG = { client_id: ACCOUNT, client_secret: "wrong" };
    /** An engine with two accounts. */
    const two: ServiceAccountResolver = async (accountId, secretHash) =>
      accountId === OTHER.client_id && secretHash === sha256(OTHER.client_secret)
        ? { subject: ACCOUNT, claims: CLAIMS }
        : engine(accountId, secretHash);

    async function statuses(auth: ReturnType<typeof target>["auth"], ...bodies: unknown[]) {
      const found: number[] = [];
      for (const body of bodies) found.push((await publicCall(auth, PATH, { body })).status);
      return found;
    }

    afterEach(() => {
      vi.useRealTimers();
    });

    it("by address while nobody knows the account", async () => {
      const { auth } = target(two, "2");
      expect(await statuses(auth, WRONG, {}, WRONG)).toEqual([401, 401, 429]);
      // Whoever comes from there has to wait, even with the right secret.
      const refused = await publicCall(auth, PATH, { body: MINE });
      expect(refused.status).toBe(429);
      expect(Number(refused.headers.get("x-retry-after"))).toBeGreaterThan(50);
      expect(await refused.json()).toEqual({
        message: "Too many requests. Please try again later.",
      });
    });

    it("by account once it is known, so a busy one slows down no other", async () => {
      const { auth } = target(two, "2");
      expect(await statuses(auth, MINE, MINE, MINE, MINE)).toEqual([200, 200, 429, 429]);
      expect(await statuses(auth, OTHER, OTHER, OTHER)).toEqual([200, 200, 429]);
      // None of these was a wrong secret, so the address still has its attempts.
      expect(await statuses(auth, WRONG, WRONG, WRONG)).toEqual([401, 401, 429]);
    });

    it("anew after a minute", async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      const { auth } = target(two, "2");
      expect(await statuses(auth, MINE, MINE, MINE)).toEqual([200, 200, 429]);
      vi.setSystemTime(Date.now() + 59_000);
      expect(await statuses(auth, MINE)).toEqual([429]);
      vi.setSystemTime(Date.now() + 1_000);
      expect(await statuses(auth, MINE, MINE, MINE)).toEqual([200, 200, 429]);
    });

    it("exactly, also for requests at the same time", async () => {
      const { auth } = target(two, "4");
      // The memory adapter knows no unique keys, so the row must be there first.
      expect(await statuses(auth, MINE)).toEqual([200]);
      const answers = await Promise.all(
        Array.from({ length: 8 }, () => publicCall(auth, PATH, { body: MINE })),
      );
      expect(answers.filter((answer) => answer.status === 200)).toHaveLength(3);
      expect(answers.filter((answer) => answer.status === 429)).toHaveLength(5);
    });

    it("not when the engine is away: that is nobody's mistake", async () => {
      vi.spyOn(console, "error").mockImplementation(() => undefined);
      let away = true;
      const { auth } = target(async (...asked) => {
        if (away) throw new ClaimsUnavailableError("engine unreachable");
        return engine(...asked);
      }, "1");
      expect(await statuses(auth, MINE, MINE, MINE)).toEqual([503, 503, 503]);
      away = false;
      expect(await statuses(auth, MINE)).toEqual([200]);
    });
  });

  it("says 503 when the engine is away, and logs no secret", async () => {
    const lines: unknown[] = [];
    for (const level of ["log", "info", "warn", "error"] as const) {
      vi.spyOn(console, level).mockImplementation((...args: unknown[]) => {
        lines.push(...args);
      });
    }
    const { auth } = target(async () => {
      throw new ClaimsUnavailableError("engine unreachable");
    });
    const response = await publicCall(auth, PATH, {
      body: { client_id: ACCOUNT, client_secret: SECRET },
    });
    expect(response.status).toBe(503);
    const logged = JSON.stringify(lines.map(String)) + (await response.text());
    expect(logged).toContain("engine unreachable");
    expect(logged).not.toContain(SECRET);
    expect(logged).not.toContain(sha256(SECRET));
  });
});

describe("engineServiceAccounts", () => {
  function answering(status: number, body: unknown) {
    const calls: { url: string; init: RequestInit | undefined }[] = [];
    const impl = (async (input: string | URL | Request, init?: RequestInit) => {
      calls.push({ url: input instanceof Request ? input.url : input.toString(), init });
      return new Response(JSON.stringify(body), { status });
    }) as typeof fetch;
    return { calls, ask: engineServiceAccounts("http://engine:8003/", INTERNAL_SECRET, impl) };
  }

  it("asks again when no answer came", async () => {
    const answers = [new TypeError("fetch failed"), { sub: IDENTITY, claims: CLAIMS }];
    const impl = (() => {
      const next = answers.shift();
      return next instanceof Error
        ? Promise.reject(next)
        : Promise.resolve(new Response(JSON.stringify(next), { status: 200 }));
    }) as typeof fetch;
    const limits = { attemptMs: 1000, totalMs: 1000, pauseMs: 1 };
    const ask = engineServiceAccounts("http://engine:8003", INTERNAL_SECRET, impl, limits);
    expect(await ask(ACCOUNT, sha256(SECRET))).toEqual({ subject: IDENTITY, claims: CLAIMS });
    expect(answers).toEqual([]);
  });

  it("gives up after a while, and never calls that a wrong secret", async () => {
    const impl = (() => Promise.reject(new TypeError("fetch failed"))) as typeof fetch;
    const limits = { attemptMs: 10, totalMs: 20, pauseMs: 1 };
    const ask = engineServiceAccounts("http://engine:8003", INTERNAL_SECRET, impl, limits);
    await expect(ask(ACCOUNT, sha256(SECRET))).rejects.toThrow(ClaimsUnavailableError);
  });

  it.each([404, 422, 500])("takes an answer of %i as final", async (status) => {
    const { calls, ask } = answering(status, {});
    await ask(ACCOUNT, sha256(SECRET)).catch(() => undefined);
    expect(calls).toHaveLength(1);
  });

  it("sends the hash with the internal secret", async () => {
    const { calls, ask } = answering(200, { sub: IDENTITY, claims: CLAIMS });
    expect(await ask(ACCOUNT, sha256(SECRET))).toEqual({ subject: IDENTITY, claims: CLAIMS });
    expect(calls[0]?.url).toBe("http://engine:8003/internal/v1/service-account-claims");
    const headers = new Headers(calls[0]?.init?.headers);
    expect(headers.get("authorization")).toBe(`Bearer ${INTERNAL_SECRET}`);
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ account_id: ACCOUNT, secret_hash: sha256(SECRET) }),
    );
  });

  it.each([404, 422])("reads %i as an unknown pair", async (status) => {
    expect(await answering(status, {}).ask(ACCOUNT, "x")).toBeNull();
  });

  it.each([
    ["an engine error", 500, {}],
    ["no subject", 200, { claims: CLAIMS }],
    ["a person's claims", 200, { sub: IDENTITY, claims: { ...CLAIMS, principal_type: "user" } }],
    ["roles", 200, { sub: IDENTITY, claims: { ...CLAIMS, roles: ["Tenant Admin"] } }],
    ["a platform admin", 200, { sub: IDENTITY, claims: { ...CLAIMS, platform_admin: true } }],
    ["no secret id", 200, { sub: IDENTITY, claims: { ...CLAIMS, secret_id: "x" } }],
  ])("throws on %s instead of signing it", async (_what, status, body) => {
    await expect(answering(status, body).ask(ACCOUNT, "x")).rejects.toThrow(ClaimsUnavailableError);
  });
});
