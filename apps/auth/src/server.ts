/**
 * The sidecar's two HTTP listeners.
 *
 * - **Public** (`AUTH_HOST:AUTH_PORT`): `/health` and the BetterAuth
 *   endpoints under the base path (`/auth`), including `/auth/jwks`. This is
 *   what the web origin proxies to. Anything under `/internal` is 404 here.
 * - **Internal** (`AUTH_INTERNAL_HOST:AUTH_INTERNAL_PORT`, loopback by
 *   default): `/health` and the engine-only `/internal/v1` admin API. It is
 *   never published or proxied.
 *
 * Both refuse any request whose raw path could be normalised into another
 * route (`..` or `.` segments, encoded dots, slashes or backslashes): the
 * proxies forward the raw URI, so routing must never depend on what a
 * normaliser makes of it.
 */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { toNodeHandler } from "better-auth/node";
import type { Auth } from "./auth.ts";
import type { AuthSettings } from "./config.ts";
import { INTERNAL_PREFIX, internalHandler } from "./internal.ts";
import type { Mailer } from "./mailer.ts";

/** Internal request bodies are small JSON objects. */
const MAX_INTERNAL_BODY_BYTES = 64 * 1024;

/** The header BetterAuth reads the client address from. */
export const CLIENT_IP_HEADER = "x-forwarded-for";

export interface ServerDependencies {
  auth: Auth;
  settings: AuthSettings;
  mailer: Mailer | null;
  /** Readiness probe (database reachable). */
  ready: () => Promise<boolean>;
}

type Listener = (request: IncomingMessage, response: ServerResponse) => Promise<void>;
type RouteHandler = (
  request: IncomingMessage,
  response: ServerResponse,
  path: string,
) => Promise<void>;

function send(response: ServerResponse, status: number, body?: unknown): void {
  response.statusCode = status;
  response.setHeader("Cache-Control", "no-store");
  if (body === undefined) {
    response.end();
    return;
  }
  response.setHeader("Content-Type", "application/json");
  response.end(JSON.stringify(body));
}

async function readJson(request: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of request) {
    const buffer = chunk as Buffer;
    size += buffer.length;
    if (size > MAX_INTERNAL_BODY_BYTES) throw new RangeError("request body too large");
    chunks.push(buffer);
  }
  if (size === 0) return undefined;
  return JSON.parse(Buffer.concat(chunks).toString("utf8")) as unknown;
}

const SUSPICIOUS_PATH = /\\|%2e|%2f|%5c|%00/i;

/**
 * The raw request path when it is safe to route on, otherwise null: no
 * encoded dots, slashes or backslashes, no `.`/`..` segments, and a path
 * the URL normaliser leaves unchanged.
 */
export function safePath(rawUrl: string | undefined): string | null {
  const raw = rawUrl ?? "/";
  if (!raw.startsWith("/")) return null;
  const path = raw.split(/[?#]/, 1)[0] ?? "";
  if (SUSPICIOUS_PATH.test(path)) return null;
  if (path.split("/").some((segment) => segment === "." || segment === "..")) return null;
  let normalised: string;
  try {
    normalised = new URL(path, "http://sidecar").pathname;
  } catch {
    return null;
  }
  return normalised === path ? path : null;
}

function within(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}/`);
}

/** `::ffff:a.b.c.d` (IPv4 mapped into IPv6) as plain IPv4. */
export function plainAddress(address: string): string {
  return address.startsWith("::ffff:") && address.includes(".") ? address.slice(7) : address;
}

function ipv4ToNumber(address: string): number | null {
  const parts = address.split(".");
  if (parts.length !== 4) return null;
  let value = 0;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const octet = Number(part);
    if (octet > 255) return null;
    value = value * 256 + octet;
  }
  return value;
}

/** Whether `address` is one of the trusted proxies (exact address or IPv4 CIDR). */
export function isTrustedProxy(address: string, trusted: readonly string[]): boolean {
  const peer = plainAddress(address);
  return trusted.some((entry) => {
    const [base, bits] = entry.split("/", 2);
    if (bits === undefined) return plainAddress(entry) === peer;
    const peerValue = ipv4ToNumber(peer);
    const baseValue = ipv4ToNumber(base ?? "");
    const prefix = Number(bits);
    if (peerValue === null || baseValue === null || !Number.isInteger(prefix)) return false;
    if (prefix < 0 || prefix > 32) return false;
    const size = 2 ** (32 - prefix);
    return Math.floor(peerValue / size) === Math.floor(baseValue / size);
  });
}

/**
 * Pin the client address BetterAuth reads. A forwarded chain is kept only
 * when the socket peer is a trusted proxy (BetterAuth then walks it past the
 * same trusted hops); otherwise any client-supplied header is replaced by
 * the socket address, so a spoofed header cannot dodge the rate limit.
 */
export function pinClientAddress(request: IncomingMessage, trusted: readonly string[]): void {
  const peer = plainAddress(request.socket.remoteAddress ?? "");
  const forwarded = request.headers[CLIENT_IP_HEADER];
  if (peer !== "" && typeof forwarded === "string" && isTrustedProxy(peer, trusted)) return;
  if (peer === "") {
    // Without a peer address nothing can be trusted; BetterAuth then uses
    // its own fallback rather than a client-supplied value.
    Reflect.deleteProperty(request.headers, CLIENT_IP_HEADER);
    return;
  }
  request.headers[CLIENT_IP_HEADER] = peer;
}

function guarded(handle: RouteHandler): Listener {
  return async (request, response) => {
    const path = safePath(request.url);
    if (path === null) {
      send(response, 400, { code: "invalid_path" });
      return;
    }
    try {
      await handle(request, response, path);
    } catch (error) {
      console.error("auth sidecar request failed", error instanceof Error ? error.message : error);
      if (!response.headersSent) send(response, 500, { code: "internal_error" });
      else response.end();
    }
  };
}

async function health(deps: ServerDependencies, response: ServerResponse): Promise<void> {
  const ok = await deps.ready().catch(() => false);
  send(response, ok ? 200 : 503, { status: ok ? "ok" : "unavailable" });
}

/** The public listener: `/health` and the BetterAuth endpoints only. */
export function publicListener(deps: ServerDependencies): Listener {
  const authHandler = toNodeHandler(deps.auth);
  const { basePath, trustedProxies } = deps.settings;
  return guarded(async (request, response, path) => {
    if (path === "/health") {
      await health(deps, response);
      return;
    }
    if (within(path, basePath)) {
      pinClientAddress(request, trustedProxies);
      await authHandler(request, response);
      return;
    }
    send(response, 404, { code: "not_found" });
  });
}

/** The internal listener: `/health` and the engine-only admin API only. */
export function internalListener(deps: ServerDependencies): Listener {
  const internal = internalHandler(deps);
  return guarded(async (request, response, path) => {
    if (path === "/health") {
      await health(deps, response);
      return;
    }
    if (!within(path, INTERNAL_PREFIX)) {
      send(response, 404, { code: "not_found" });
      return;
    }
    let body: unknown;
    try {
      body = await readJson(request);
    } catch {
      send(response, 400, { code: "invalid_body", detail: "body must be a small JSON object" });
      return;
    }
    const result = await internal({
      method: request.method ?? "GET",
      path,
      authorization: request.headers.authorization,
      body,
    });
    send(response, result.status, result.body);
  });
}

function serve(listener: Listener): Server {
  return createServer((request, response) => void listener(request, response));
}

export function createPublicServer(deps: ServerDependencies): Server {
  return serve(publicListener(deps));
}

export function createInternalServer(deps: ServerDependencies): Server {
  return serve(internalListener(deps));
}
