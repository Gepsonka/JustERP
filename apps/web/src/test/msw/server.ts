import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

/**
 * Shared MSW server; each test file registers its handlers with `server.use(...)`.
 *
 * The default handler answers document shares with 403 (no `share` right),
 * so form tests that never touch sharing stay quiet: `useShareRight`
 * resolves to false and the More menu keeps its placeholder. Tests that
 * exercise sharing register their own handlers, which take precedence.
 */
export const server = setupServer(
  http.get("/api/v1/shares", () =>
    HttpResponse.json({ title: "share not allowed" }, { status: 403 }),
  ),
);
