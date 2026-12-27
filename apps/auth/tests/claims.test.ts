/**
 * Token claims from the engine: the resolver sends the internal secret and
 * fails (never answers empty claims) on any refusal, error or bad body, so
 * no access token is minted without its kernel claims.
 */
import { describe, expect, it } from "vitest";
import { CLAIMS_LIMITS, ClaimsUnavailableError, engineClaims, parseClaims } from "../src/auth.ts";
import { loadSettings } from "../src/config.ts";
import { internalHandler } from "../src/internal.ts";
import { cookieFrom, INTERNAL_SECRET, memoryAuth, publicCall } from "./helpers.ts";

const USER = "6f1c2a4e-8b3d-4c5e-9f60-1a2b3c4d5e6f";
const TENANT = "0b9d6f3a-4c2e-4a51-8e7f-2d3c4b5a6e7f";
const MEMBER = {
  tenant_id: TENANT,
  principal_type: "user",
  roles: ["Tenant Admin"],
  platform_admin: false,
};

/** Quick limits: a few attempts within a fraction of a second. */
const SHORT = { attemptMs: 20, totalMs: 200, pauseMs: 5 };

interface Recorded {
  url: string;
  init: RequestInit | undefined;
}

function fakeFetch(answer: () => Response | Promise<Response>) {
  const calls: Recorded[] = [];
  const impl = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: input instanceof Request ? input.url : input.toString(), init });
    return answer();
  }) as typeof fetch;
  return { calls, impl };
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("engineClaims", () => {
  it("calls the engine's token-claims endpoint with the bearer secret", async () => {
    const { calls, impl } = fakeFetch(() => jsonResponse(200, MEMBER));
    const resolve = engineClaims("http://engine.internal:8003/", INTERNAL_SECRET, impl);
    expect(await resolve(USER)).toEqual(MEMBER);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe(`http://engine.internal:8003/internal/v1/token-claims/${USER}`);
    const headers = new Headers(calls[0]?.init?.headers);
    expect(headers.get("authorization")).toBe(`Bearer ${INTERNAL_SECRET}`);
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");
  });

  it("refuses an answer that is not the engine's claims shape", async () => {
    const { impl } = fakeFetch(() =>
      jsonResponse(200, { ...MEMBER, platform_admin: "yes", tenant_id: "t-1" }),
    );
    await expect(engineClaims("http://engine", "s", impl)(USER)).rejects.toThrow(
      ClaimsUnavailableError,
    );
  });

  it.each([401, 403, 404, 500, 503])("throws on HTTP %i", async (status) => {
    const { impl } = fakeFetch(() => jsonResponse(status, { code: "nope" }));
    await expect(engineClaims("http://engine", "s", impl)(USER)).rejects.toThrow(
      ClaimsUnavailableError,
    );
  });

  it("throws when the engine is unreachable", async () => {
    const { impl } = fakeFetch(() => Promise.reject(new TypeError("fetch failed")));
    await expect(engineClaims("http://engine", "s", impl, SHORT)(USER)).rejects.toThrow(
      /engine unreachable/,
    );
  });

  it("asks an engine that did not answer again", async () => {
    let asked = 0;
    const { calls, impl } = fakeFetch(() => {
      asked += 1;
      return asked < 3
        ? Promise.reject(new TypeError("fetch failed"))
        : Promise.resolve(jsonResponse(200, MEMBER));
    });
    expect(await engineClaims("http://engine", "s", impl, SHORT)(USER)).toEqual(MEMBER);
    expect(calls).toHaveLength(3);
  });

  it("outlasts an attempt whose name lookup got lost", async () => {
    let asked = 0;
    const lostOnce = (async (_input: string | URL | Request, init?: RequestInit) => {
      asked += 1;
      if (asked > 1) return jsonResponse(200, MEMBER);
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      });
    }) as typeof fetch;
    expect(await engineClaims("http://engine", "s", lostOnce, SHORT)(USER)).toEqual(MEMBER);
    expect(asked).toBe(2);
  });

  it("does not repeat a question the engine answered with an error", async () => {
    const { calls, impl } = fakeFetch(() => jsonResponse(503, { code: "nope" }));
    await expect(engineClaims("http://engine", "s", impl, SHORT)(USER)).rejects.toThrow(/503/);
    expect(calls).toHaveLength(1);
  });

  it("gives up on an engine that does not answer", async () => {
    expect(CLAIMS_LIMITS.attemptMs).toBeLessThanOrEqual(10_000);
    expect(CLAIMS_LIMITS.totalMs).toBeLessThanOrEqual(15_000);
    // A hung engine: the request only ends when its signal aborts.
    const hung = (async (_input: string | URL | Request, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      })) as typeof fetch;
    const started = performance.now();
    await expect(engineClaims("http://engine", "s", hung, SHORT)(USER)).rejects.toThrow(
      /engine unreachable/,
    );
    expect(performance.now() - started).toBeLessThan(SHORT.totalMs + 1000);
  });

  it.each([
    ["an array", "[]"],
    ["null", "null"],
    ["a string", '"claims"'],
    ["a number", "1"],
    ["not JSON", "<html>"],
  ])("throws when the body is %s", async (_, text) => {
    const { impl } = fakeFetch(() => new Response(text, { status: 200 }));
    await expect(engineClaims("http://engine", "s", impl)(USER)).rejects.toThrow(
      ClaimsUnavailableError,
    );
  });

  it("fails the token request instead of minting a token without claims", async () => {
    const { impl } = fakeFetch(() => jsonResponse(500, { code: "boom" }));
    const target = memoryAuth({ claims: engineClaims("http://engine", INTERNAL_SECRET, impl) });
    const created = await internalHandler(target)({
      method: "POST",
      path: "/internal/v1/users",
      authorization: `Bearer ${INTERNAL_SECRET}`,
      body: { email: "claims-down@example.com", password: "correct-horse-1", email_verified: true },
    });
    expect(created.status).toBe(201);
    const signedIn = await publicCall(target.auth, "/sign-in/email", {
      body: { email: "claims-down@example.com", password: "correct-horse-1" },
    });
    expect(signedIn.status).toBe(200);
    const token = await publicCall(target.auth, "/token", { cookie: cookieFrom(signedIn) });
    expect(token.status).not.toBe(200);
    expect(await token.text()).not.toMatch(/"token"\s*:/);
  });
});

describe("ENGINE_INTERNAL_URL", () => {
  const BASE = {
    AUTH_PUBLIC_URL: "https://erp.example.com",
    AUTH_DATABASE_URL: "postgresql://erp_auth@db/justerp_identity",
    AUTH_SECRET: "secret",
    JWT_ISS: "https://erp.example.com/auth",
    JWT_AUD: "authenticated",
  };

  it("defaults to the local engine while the internal secret is unset", () => {
    expect(loadSettings(BASE).engineInternalUrl).toBe("http://127.0.0.1:8003");
  });

  it("is required once the internal secret is set", () => {
    expect(() => loadSettings({ ...BASE, AUTH_INTERNAL_SECRET: "s3cret" })).toThrow(
      "ENGINE_INTERNAL_URL is not configured",
    );
    expect(
      loadSettings({
        ...BASE,
        AUTH_INTERNAL_SECRET: "s3cret",
        ENGINE_INTERNAL_URL: "http://api:8003/",
      }).engineInternalUrl,
    ).toBe("http://api:8003");
  });

  it("must be an http(s) URL", () => {
    expect(() => loadSettings({ ...BASE, ENGINE_INTERNAL_URL: "not a url" })).toThrow(
      "ENGINE_INTERNAL_URL must be an http(s) URL",
    );
    expect(() => loadSettings({ ...BASE, ENGINE_INTERNAL_URL: "file:///etc/passwd" })).toThrow(
      "ENGINE_INTERNAL_URL must be an http(s) URL",
    );
  });
});

describe("parseClaims", () => {
  const SERVICE = {
    tenant_id: TENANT,
    principal_type: "service",
    secret_id: USER,
    platform_admin: false,
  };
  const STRANGER = { principal_type: "user", roles: [], platform_admin: true };

  it.each([
    ["a member", MEMBER],
    ["a person without a membership", STRANGER],
  ])("accepts the claims of %s", (_, claims) => {
    expect(parseClaims(claims)).toEqual(claims);
  });

  it("accepts a service account's claims only where they are asked for", () => {
    expect(parseClaims(SERVICE, "service")).toEqual(SERVICE);
    expect(() => parseClaims(SERVICE)).toThrow(ClaimsUnavailableError);
    expect(() => parseClaims(MEMBER, "service")).toThrow(ClaimsUnavailableError);
  });

  it.each([
    ["roles", { ...SERVICE, roles: [] }],
    ["scopes", { ...SERVICE, scopes: [] }],
    ["no tenant", { ...SERVICE, tenant_id: undefined }],
    ["no secret", { ...SERVICE, secret_id: undefined }],
  ])("refuses a service account with %s", (_, body) => {
    const json: unknown = JSON.parse(JSON.stringify(body));
    expect(() => parseClaims(json, "service")).toThrow(ClaimsUnavailableError);
  });

  it.each([
    ["an empty object", {}],
    ["an unknown principal type", { ...MEMBER, principal_type: "admin" }],
    ["no principal type", { tenant_id: TENANT, roles: [], platform_admin: false }],
    ["a tenant id that is not a UUID", { ...MEMBER, tenant_id: "t-1" }],
    ["a numeric tenant id", { ...MEMBER, tenant_id: 1 }],
    ["a null tenant id", { ...MEMBER, tenant_id: null }],
    ["roles that are not strings", { ...MEMBER, roles: [1] }],
    ["roles that are not a list", { ...MEMBER, roles: "Administrator" }],
    ["no roles", { tenant_id: TENANT, principal_type: "user", platform_admin: false }],
    ["scopes on a person", { ...MEMBER, scopes: [] }],
    ["platform_admin as a string", { ...MEMBER, platform_admin: "true" }],
    ["no platform_admin", { tenant_id: TENANT, principal_type: "user", roles: [] }],
    ["an extra claim", { ...MEMBER, email: "someone@example.com" }],
    ["an array", [MEMBER]],
    ["null", null],
  ])("refuses %s", (_, body) => {
    const json: unknown = body === null ? null : JSON.parse(JSON.stringify(body));
    expect(() => parseClaims(json)).toThrow(ClaimsUnavailableError);
  });
});
