/**
 * The API as these tests see it: behind the global `fetch`, so a page's
 * requests go through the engine's real helper, and refusing whatever
 * comes without the session's token, as the server does (issue #468).
 */
import { useSessionStore } from "@justerp/engine";
import { vi } from "vitest";

export const TOKEN = "session-token";

export function signIn(tenantId = "tenant-1"): void {
  useSessionStore
    .getState()
    .setSession({ tenantId, userId: "user-1", accessToken: TOKEN, roles: ["Tenant Admin"] });
}

/**
 * `handler` returns a `Response`, a status for a refusal, or a JSON body.
 * Returns the requests as `METHOD url`, in order.
 */
export function mockApi(handler: (url: string, init?: RequestInit) => unknown): string[] {
  const calls: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    calls.push(`${init?.method ?? "GET"} ${url}`);
    if (new Headers(init?.headers).get("authorization") !== `Bearer ${TOKEN}`) {
      return Promise.resolve(Response.json({ detail: "Missing bearer token" }, { status: 401 }));
    }
    const answer = handler(url, init);
    if (answer instanceof Response) return Promise.resolve(answer);
    return Promise.resolve(
      typeof answer === "number" ? Response.json({}, { status: answer }) : Response.json(answer),
    );
  });
  return calls;
}
