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
      lastAuth = (init?.headers as Record<string, string>)["Authorization"] ?? "";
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
    })("tenant:tenant-1:test.Customer");
    channel.on("broadcast", { event: "change" }, ({ payload }) => {
      seen.push(payload);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(1));
    expect(seen[0]).toEqual({
      entity: "test.Customer",
      id: "rec-1",
      version: 2,
      event: "updated",
    });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(lastUrl).toBe(ENTITY_URL);
    expect(lastAuth).toBe("Bearer token-1");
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
    })("tenant:tenant-1:test.Customer");
    channel.on("broadcast", { event: "change" }, ({ payload }) => {
      seen.push(payload);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(1));
    expect(calls).toBeGreaterThanOrEqual(2);
    expect(seen[0]).toMatchObject({ id: "rec-9" });
    channel.unsubscribe();
  });

  it("refetches the token on 401 and retries with the new token", async () => {
    const seen: unknown[] = [];
    const sent: Array<string | undefined> = [];
    const fetchImpl = vi.fn(async (_input: string, init?: RequestInit) => {
      const headers = init?.headers as Record<string, string>;
      sent.push(headers["Authorization"]);
      if (headers["Authorization"] === "Bearer old-token") {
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
    })("tenant:tenant-1:test.Customer");
    channel.on("broadcast", { event: "change" }, ({ payload }) => {
      seen.push(payload);
    });
    channel.subscribe();
    await vi.waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(1));
    expect(sent[0]).toBe("Bearer old-token");
    expect(sent[1]).toBe("Bearer new-token");
    expect(seen[0]).toMatchObject({ id: "rec-2", version: 3 });
    channel.unsubscribe();
  });
});
