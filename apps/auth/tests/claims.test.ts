/**
 * Token claims from the engine: the resolver sends the internal secret and
 * fails (never answers empty claims) on any refusal, error or bad body, so
 * no access token is minted without its kernel claims.
 */
import { describe, expect, it } from "vitest";
import { CLAIMS_TIMEOUT_MS, ClaimsUnavailableError, engineClaims } from "../src/auth.ts";
import { loadSettings } from "../src/config.ts";
import { internalHandler } from "../src/internal.ts";
import { cookieFrom, INTERNAL_SECRET, memoryAuth, publicCall } from "./helpers.ts";

const USER = "6f1c2a4e-8b3d-4c5e-9f60-1a2b3c4d5e6f";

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
    const claims = { tenant_id: "t-1", principal_type: "user", roles: ["Tenant Admin"] };
    const { calls, impl } = fakeFetch(() => jsonResponse(200, claims));
    const resolve = engineClaims("http://engine.internal:8000/", INTERNAL_SECRET, impl);
    expect(await resolve(USER)).toEqual(claims);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe(`http://engine.internal:8000/internal/v1/token-claims/${USER}`);
    const headers = new Headers(calls[0]?.init?.headers);
    expect(headers.get("authorization")).toBe(`Bearer ${INTERNAL_SECRET}`);
    expect(calls[0]?.init?.method ?? "GET").toBe("GET");
  });

  it("answers an empty object when the engine says so", async () => {
    const { impl } = fakeFetch(() => jsonResponse(200, {}));
    expect(await engineClaims("http://engine", "s", impl)(USER)).toEqual({});
  });

  it.each([401, 403, 404, 500, 503])("throws on HTTP %i", async (status) => {
    const { impl } = fakeFetch(() => jsonResponse(status, { code: "nope" }));
    await expect(engineClaims("http://engine", "s", impl)(USER)).rejects.toThrow(
      ClaimsUnavailableError,
    );
  });

  it("throws when the engine is unreachable", async () => {
    const { impl } = fakeFetch(() => Promise.reject(new TypeError("fetch failed")));
    await expect(engineClaims("http://engine", "s", impl)(USER)).rejects.toThrow(
      /engine unreachable/,
    );
  });

  it("gives up on an engine that does not answer", async () => {
    expect(CLAIMS_TIMEOUT_MS).toBeLessThanOrEqual(10_000);
    // A hung engine: the request only ends when its signal aborts.
    const hung = (async (_input: string | URL | Request, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      })) as typeof fetch;
    await expect(engineClaims("http://engine", "s", hung, 20)(USER)).rejects.toThrow(
      /engine unreachable/,
    );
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
