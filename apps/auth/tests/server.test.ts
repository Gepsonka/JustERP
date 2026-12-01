/**
 * The two listeners over real sockets: path hardening, the split between
 * the public and the internal API, and the client address the sign-in
 * rate limit keys on.
 */
import { request as httpRequest, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it } from "vitest";
import {
  createInternalServer,
  createPublicServer,
  isTrustedProxy,
  safePath,
} from "../src/server.ts";
import { INTERNAL_SECRET, memoryAuth, testSettings, WEB_URL, type TestAuth } from "./helpers.ts";

interface RawResponse {
  status: number;
  body: string;
}

const servers: Server[] = [];

afterEach(async () => {
  await Promise.all(
    servers
      .splice(0)
      .map((server) => new Promise<void>((resolve) => server.close(() => resolve()))),
  );
});

async function listen(server: Server): Promise<number> {
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
  return (server.address() as AddressInfo).port;
}

async function start(target: TestAuth): Promise<{ publicPort: number; internalPort: number }> {
  const deps = { ...target, ready: () => Promise.resolve(true) };
  return {
    publicPort: await listen(createPublicServer(deps)),
    internalPort: await listen(createInternalServer(deps)),
  };
}

/** A request with the path sent exactly as given (no client-side normalising). */
function raw(
  port: number,
  method: string,
  path: string,
  headers: Record<string, string> = {},
  body?: unknown,
): Promise<RawResponse> {
  return new Promise((resolve, reject) => {
    const payload = body === undefined ? undefined : JSON.stringify(body);
    const req = httpRequest(
      {
        host: "127.0.0.1",
        port,
        method,
        path,
        headers: {
          ...(payload === undefined ? {} : { "content-type": "application/json" }),
          ...headers,
        },
      },
      (res) => {
        let text = "";
        res.setEncoding("utf8");
        res.on("data", (chunk: string) => (text += chunk));
        res.on("end", () => resolve({ status: res.statusCode ?? 0, body: text }));
      },
    );
    req.on("error", reject);
    if (payload !== undefined) req.write(payload);
    req.end();
  });
}

const BEARER = { authorization: `Bearer ${INTERNAL_SECRET}` };

describe("path hardening", () => {
  it.each([
    "/auth/%2e%2e/internal/v1/config",
    "/auth/%2E%2E/internal/v1/config",
    "/auth/..\\internal/v1/config",
    "/auth/./../internal/v1/config",
    "/auth/../internal/v1/config",
    "/auth/%2finternal/v1/config",
    "/auth/%5cinternal/v1/config",
    "/auth/./token",
  ])("refuses %s before any handler", (path) => {
    expect(safePath(path)).toBeNull();
  });

  it("keeps ordinary paths and drops the query", () => {
    expect(safePath("/auth/get-session?x=..")).toBe("/auth/get-session");
    expect(safePath("/internal/v1/users/abc")).toBe("/internal/v1/users/abc");
  });

  it.each([
    "/auth/%2e%2e/internal/v1/config",
    "/auth/..\\internal/v1/config",
    "/auth/./../internal/v1/config",
    "/auth/../internal/v1/config",
  ])("the public listener never reaches the internal API through %s", async (path) => {
    const { publicPort } = await start(memoryAuth());
    const response = await raw(publicPort, "GET", path, BEARER);
    expect([400, 404]).toContain(response.status);
    expect(response.body).not.toContain("signup_enabled");
  });
});

describe("listener split", () => {
  it("answers the internal API only on the internal listener", async () => {
    const { publicPort, internalPort } = await start(memoryAuth());
    expect((await raw(publicPort, "GET", "/internal/v1/config", BEARER)).status).toBe(404);
    const internal = await raw(internalPort, "GET", "/internal/v1/config", BEARER);
    expect(internal.status).toBe(200);
    expect(internal.body).toContain("signup_enabled");
  });

  it("does not serve the public auth endpoints on the internal listener", async () => {
    const { internalPort } = await start(memoryAuth());
    expect((await raw(internalPort, "GET", "/auth/jwks")).status).toBe(404);
  });

  it("serves health on both", async () => {
    const { publicPort, internalPort } = await start(memoryAuth());
    expect((await raw(publicPort, "GET", "/health")).status).toBe(200);
    expect((await raw(internalPort, "GET", "/health")).status).toBe(200);
  });
});

describe("client address for rate limits", () => {
  async function signInStatuses(target: TestAuth, attempts: number): Promise<number[]> {
    const { publicPort, internalPort } = await start(target);
    await raw(internalPort, "POST", "/internal/v1/users", BEARER, {
      email: "limited@example.com",
      password: "correct-horse-1",
      email_verified: true,
    });
    const statuses: number[] = [];
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      const response = await raw(
        publicPort,
        "POST",
        "/auth/sign-in/email",
        { origin: WEB_URL, "x-forwarded-for": `10.8.${attempt}.${attempt}` },
        { email: "limited@example.com", password: "wrong-password" },
      );
      statuses.push(response.status);
    }
    return statuses;
  }

  it("ignores X-Forwarded-For from an untrusted peer (rotating it still hits 429)", async () => {
    const target = memoryAuth({ settings: testSettings({ AUTH_SIGN_IN_RATE_LIMIT: "3" }) });
    expect(await signInStatuses(target, 5)).toContain(429);
  });

  it("honours X-Forwarded-For from a trusted proxy", async () => {
    const target = memoryAuth({
      settings: testSettings({ AUTH_SIGN_IN_RATE_LIMIT: "3", AUTH_TRUSTED_PROXIES: "127.0.0.1" }),
    });
    expect(await signInStatuses(target, 5)).not.toContain(429);
  });

  it("matches trusted proxies by address or IPv4 CIDR", () => {
    expect(isTrustedProxy("::ffff:10.1.2.3", ["10.0.0.0/8"])).toBe(true);
    expect(isTrustedProxy("10.1.2.3", ["10.1.2.3"])).toBe(true);
    expect(isTrustedProxy("11.1.2.3", ["10.0.0.0/8"])).toBe(false);
    expect(isTrustedProxy("10.1.2.3", [])).toBe(false);
  });
});
