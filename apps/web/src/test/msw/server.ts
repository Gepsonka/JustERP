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
  // Forms ask what the user may do with a record. Without an answer the rights
  // in the metadata decide, which is what most tests are about.
  http.get("/api/v1/resource/:entity/:id/rights", () =>
    HttpResponse.json({ title: "not found" }, { status: 404 }),
  ),
  // Live hints stream behind every view test: views subscribe through
  // the SSE factory, which would otherwise hit `onUnhandledRequest`.
  // The stream stays open (one comment, then silence) so subscribers
  // never reconnect mid-test; hook behavior itself is covered in
  // `engine/realtime.test` and `engine/realtime.sse.test`.
  http.get("/api/v1/realtime/stream", () => {
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(": connected\n\n"));
      },
    });
    return new HttpResponse(stream, {
      headers: { "Content-Type": "text/event-stream" },
    });
  }),
);
