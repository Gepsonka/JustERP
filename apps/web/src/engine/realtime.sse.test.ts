import { describe, expect, it, vi } from "vitest";
import { createSseChannelFactory } from "./realtime.js";

const ENTITY_URL = "/api/v1/realtime/stream?entity=test.Customer";

function sseStream(chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
}

function okResponse(chunks: string[]): Response {
  return { ok: true, status: 200, body: sseStream(chunks) } as Response;
}

describe("sseChannelFactory", () => {
  it("parses data events and ignores heartbeat comments", async () => {
    const seen: unknown[] = [];
    let lastUrl = "";
    let lastAuth = "";
    const fetchImpl = vi.fn(async (input: string, init?: RequestInit) => {
      lastUrl = input;
      lastAuth = (init?.headers as Record<string, string>).Authorization ?? "";
      await new Promise((resolve) => setTimeout(resolve, 50));
      return okResponse([
        ": connected\n\n",
        'data: {"entity":"test.Customer","id":"rec-1","version":2,"event":"updated"}\n\n',
        ": heartbeat\n\n",
        "data: not-json\n\n",
      ]);
    });
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => "token-1",
      refreshToken: async () => null,
      initialBackoffMs: 5,
      maxBackoffMs: 5,
    })(["test.Customer"]);
    channel.onHint((hint) => {
      seen.push(hint);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(1));
    expect(seen[0]).toEqual({
      entity: "test.Customer",
      id: "rec-1",
      version: 2,
      event: "updated",
    });
    expect(fetchImpl.mock.calls.length).toBeGreaterThanOrEqual(1);
    expect(lastUrl).toBe(ENTITY_URL);
    expect(lastAuth).toBe("Bearer token-1");
    channel.unsubscribe();
  });

  it.each([
    ["tenant_suspended", 3],
    ["forbidden", 1],
  ])("after a 403 %s asks %i time(s)", async (type, times) => {
    const fetchImpl = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify({ type }), { status: 403 })),
    );
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => "token-1",
      refreshToken: () => Promise.resolve(null),
      initialBackoffMs: 5,
      maxBackoffMs: 5,
    })(["test.Customer"]).subscribe();
    await vi.waitFor(() => expect(fetchImpl.mock.calls.length).toBeGreaterThanOrEqual(times));
    await new Promise((resolve) => setTimeout(resolve, 30));
    channel.unsubscribe();
    if (times === 1) expect(fetchImpl).toHaveBeenCalledOnce();
  });

  it("drops valid JSON that is not a hint and hints outside the subscription", async () => {
    const seen: unknown[] = [];
    const fetchImpl = vi.fn(async () =>
      okResponse([
        // Well-formed JSON but missing hint fields.
        'data: {"ATTENTION": "all units"}\n\n',
        // Well-formed hint for an entity this stream never asked for.
        'data: {"entity":"sales.Order","id":"o-9","version":1,"event":"created"}\n\n',
        // The one hint this subscription owns.
        'data: {"entity":"test.Customer","id":"rec-1","version":1,"event":"created"}\n\n',
      ]),
    );
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => "token-1",
      refreshToken: async () => null,
      initialBackoffMs: 5,
      maxBackoffMs: 5,
    })(["test.Customer"]);
    channel.onHint((hint) => {
      seen.push(hint);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(1));
    // Reconnects keep streaming the same three lines; only the owned
    // hint is ever delivered, so every delivered payload matches it.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(seen.length).toBeGreaterThanOrEqual(1);
    for (const payload of seen) {
      expect(payload).toEqual({
        entity: "test.Customer",
        id: "rec-1",
        version: 1,
        event: "created",
      });
    }
    channel.unsubscribe();
  });

  it("reconnects with backoff after a network failure", async () => {
    const seen: unknown[] = [];
    let calls = 0;
    const fetchImpl = vi.fn(async () => {
      calls += 1;
      if (calls === 1) throw new TypeError("network down");
      return okResponse([
        'data: {"entity":"test.Customer","id":"rec-9","version":1,"event":"created"}\n\n',
      ]);
    });
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => "token-1",
      refreshToken: async () => null,
      initialBackoffMs: 5,
      maxBackoffMs: 5,
    })(["test.Customer"]);
    channel.onHint((hint) => {
      seen.push(hint);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(1));
    expect(calls).toBeGreaterThanOrEqual(2);
    expect(seen[0]).toMatchObject({ id: "rec-9" });
    channel.unsubscribe();
  });

  it("refetches the token on 401 and retries with the new token", async () => {
    const seen: unknown[] = [];
    const sent: (string | undefined)[] = [];
    const fetchImpl = vi.fn(async (_input: string, init?: RequestInit) => {
      const headers = init?.headers as Record<string, string>;
      sent.push(headers.Authorization);
      if (headers.Authorization === "Bearer old-token") {
        return { ok: false, status: 401, body: null } as unknown as Response;
      }
      return okResponse([
        'data: {"entity":"test.Customer","id":"rec-2","version":3,"event":"updated"}\n\n',
      ]);
    });
    let stored: string | null = "old-token";
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => stored,
      refreshToken: async () => {
        stored = "new-token";
        return "new-token";
      },
      initialBackoffMs: 5,
      maxBackoffMs: 5,
    })(["test.Customer"]);
    channel.onHint((hint) => {
      seen.push(hint);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(1));
    expect(sent[0]).toBe("Bearer old-token");
    expect(sent[1]).toBe("Bearer new-token");
    expect(seen[0]).toMatchObject({ id: "rec-2", version: 3 });
    channel.unsubscribe();
  });

  it("carries every subscribed entity on one stream", async () => {
    const seen: unknown[] = [];
    const urls: string[] = [];
    const fetchImpl = vi.fn(async (input: string) => {
      urls.push(input);
      return okResponse([
        'data: {"entity":"test.A","id":"a-1","version":1,"event":"created"}\n\n',
        'data: {"entity":"test.B","id":"b-1","version":4,"event":"updated"}\n\n',
      ]);
    });
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => "token-1",
      refreshToken: async () => null,
      initialBackoffMs: 5,
      maxBackoffMs: 5,
    })(["test.A", "test.B"]);
    channel.onHint((hint) => {
      seen.push(hint);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(2));
    // One URL carries both entities (no stream per entity).
    expect(urls[0]).toBe("/api/v1/realtime/stream?entity=test.A&entity=test.B");
    expect(seen).toContainEqual({
      entity: "test.A",
      id: "a-1",
      version: 1,
      event: "created",
    });
    expect(seen).toContainEqual({
      entity: "test.B",
      id: "b-1",
      version: 4,
      event: "updated",
    });
    channel.unsubscribe();
  });

  it("fires onReconnect only after a reconnect follows a connection", async () => {
    const reconnected: number[] = [];
    let calls = 0;
    const fetchImpl = vi.fn(async () => {
      calls += 1;
      if (calls === 1) {
        return okResponse([
          'data: {"entity":"test.Customer","id":"rec-1","version":1,"event":"created"}\n\n',
        ]);
      }
      // Second connection stays open: the reconnect fired on its 200.
      return { ok: true, status: 200, body: new ReadableStream<Uint8Array>() } as Response;
    });
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => "token-1",
      refreshToken: async () => null,
      initialBackoffMs: 5,
      maxBackoffMs: 5,
    })(["test.Customer"]);
    channel.onHint(() => undefined);
    channel.onReconnect?.(() => {
      reconnected.push(calls);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(calls).toBeGreaterThanOrEqual(2));
    await vi.waitFor(() => expect(reconnected).toHaveLength(1));
    // Exactly one reconnect event for the one reconnect.
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(reconnected).toHaveLength(1);
    channel.unsubscribe();
  });

  it("refreshes at most once per failing round on repeated 401s", async () => {
    let fetches = 0;
    let refreshes = 0;
    const fetchImpl = vi.fn(async () => {
      fetches += 1;
      return { ok: false, status: 401, body: null } as unknown as Response;
    });
    const channel = createSseChannelFactory({
      fetchImpl,
      getToken: () => "stale-token",
      refreshToken: async () => {
        refreshes += 1;
        return "fresh-token";
      },
      initialBackoffMs: 1000,
      maxBackoffMs: 1000,
    })(["test.Customer"]);
    channel.onHint(() => undefined);
    channel.subscribe();
    // First 401 refreshes and retries immediately; the second 401 with
    // the fresh token backs off instead of refreshing again.
    await vi.waitFor(() => expect(fetches).toBeGreaterThanOrEqual(2));
    expect(refreshes).toBe(1);
    await new Promise((resolve) => setTimeout(resolve, 250));
    expect(fetches).toBe(2);
    expect(refreshes).toBe(1);
    channel.unsubscribe();
  });
});
