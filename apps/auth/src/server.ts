/**
 * HTTP server: `/health`, the engine-only `/internal/v1` admin API, and
 * the public BetterAuth endpoints under the base path (`/auth`), which
 * include the JWKS document at `/auth/jwks`.
 */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { toNodeHandler } from "better-auth/node";
import type { Auth } from "./auth.ts";
import type { AuthSettings } from "./config.ts";
import { INTERNAL_PREFIX, internalHandler } from "./internal.ts";
import type { Mailer } from "./mailer.ts";

/** Internal request bodies are small JSON objects. */
const MAX_INTERNAL_BODY_BYTES = 64 * 1024;

export interface ServerDependencies {
  auth: Auth;
  settings: AuthSettings;
  mailer: Mailer | null;
  /** Readiness probe (database reachable). */
  ready: () => Promise<boolean>;
}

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

/** The request listener (exported for tests). */
export function requestListener(deps: ServerDependencies) {
  const authHandler = toNodeHandler(deps.auth);
  const internal = internalHandler(deps);
  const basePath = deps.settings.basePath;

  return async (request: IncomingMessage, response: ServerResponse): Promise<void> => {
    const path = new URL(request.url ?? "/", "http://sidecar").pathname;
    try {
      if (path === "/health") {
        const ok = await deps.ready().catch(() => false);
        send(response, ok ? 200 : 503, { status: ok ? "ok" : "unavailable" });
        return;
      }
      if (path === INTERNAL_PREFIX || path.startsWith(`${INTERNAL_PREFIX}/`)) {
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
        return;
      }
      if (path === basePath || path.startsWith(`${basePath}/`)) {
        // Rate limits key on the client address: behind a proxy it arrives
        // in X-Forwarded-For (nginx, the Vite dev proxy); a direct caller
        // is identified by its socket address.
        if (request.headers["x-forwarded-for"] === undefined && request.socket.remoteAddress) {
          request.headers["x-forwarded-for"] = request.socket.remoteAddress;
        }
        await authHandler(request, response);
        return;
      }
      send(response, 404, { code: "not_found" });
    } catch (error) {
      console.error("auth sidecar request failed", error instanceof Error ? error.message : error);
      if (!response.headersSent) send(response, 500, { code: "internal_error" });
      else response.end();
    }
  };
}

export function createAuthServer(deps: ServerDependencies): Server {
  const listener = requestListener(deps);
  return createServer((request, response) => void listener(request, response));
}
