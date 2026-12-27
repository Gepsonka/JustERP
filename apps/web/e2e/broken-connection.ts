/**
 * Connections that break on purpose (issue #421). `page.route` can only drop a
 * request or answer it whole. What a write must also survive needs a real
 * server: an answer that breaks off after its headers, a gateway that gave up
 * although the API went on, a request that arrives after the next one.
 */
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import type { Page } from "@playwright/test";

/** Where the connection breaks; in all but the first and the last the write takes effect at once. */
export const CUTS = ["before", "after", "body", "gateway", "late"] as const;
export type Cut = (typeof CUTS)[number];

export type Api = (request: Request) => Promise<Response>;

export interface CutRequest {
  /** What the API answered, although the page did not hear of it. */
  answer: Promise<Response>;
  /** For `late`: the request arrives at the API only now. */
  arrive: () => void;
}

/**
 * Break the connection of the next request to `path`. `api` carries it out; by
 * default that is the server the page itself comes from.
 */
export async function cutNext(
  page: Page,
  method: string,
  path: RegExp,
  cut: Cut,
  api: Api = (request) => fetch(request),
): Promise<CutRequest> {
  let arrive = (): void => undefined;
  const late = new Promise<void>((resolve) => (arrive = resolve));
  let tell: (answer: Response) => void = () => undefined;
  const answer = new Promise<Response>((resolve) => (tell = resolve));

  const origin = new URL(page.url()).origin;
  const server = createServer((incoming, outgoing) => {
    void (async () => {
      const request = await received(incoming, origin);
      if (cut === "before") return outgoing.destroy();
      if (cut === "late") {
        outgoing.destroy();
        await late;
      }
      const real = await api(request);
      tell(real.clone());
      await breakOff(outgoing, real, cut);
    })().finally(() => server.close());
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;

  let used = false;
  await page.route(path, async (route) => {
    if (used || route.request().method() !== method) return route.fallback();
    used = true;
    const { pathname, search } = new URL(route.request().url());
    await route.continue({ url: `http://127.0.0.1:${port}${pathname}${search}` });
  });
  return { answer, arrive };
}

async function received(incoming: IncomingMessage, origin: string): Promise<Request> {
  const chunks: Buffer[] = [];
  for await (const chunk of incoming) chunks.push(chunk as Buffer);
  const headers = new Headers();
  for (const [name, value] of Object.entries(incoming.headers)) {
    // About this connection, not about the request.
    if (["host", "connection", "content-length", "accept-encoding"].includes(name)) continue;
    headers.set(name, String(value));
  }
  return new Request(new URL(incoming.url ?? "/", origin), {
    method: incoming.method,
    headers,
    body: Buffer.concat(chunks),
  });
}

async function breakOff(outgoing: ServerResponse, real: Response, cut: Cut): Promise<void> {
  if (cut === "gateway") {
    outgoing.writeHead(504, { "content-type": "text/html" }).end("<h1>Gateway Timeout</h1>");
  } else if (cut === "body") {
    const body = Buffer.from(await real.arrayBuffer());
    const type = real.headers.get("content-type") ?? "application/json";
    outgoing.writeHead(real.status, { "content-type": type, "content-length": body.length });
    outgoing.write(body.subarray(0, body.length / 2), () => outgoing.destroy());
  } else {
    outgoing.destroy();
  }
}

/** An API that keeps its answers by `Idempotency-Key`, as the real one does. */
export function apiWithKeys(make: (body: unknown) => object): { api: Api; made: object[] } {
  const made: object[] = [];
  const answers = new Map<string, { sent: string; answer: object }>();
  const api = async (request: Request): Promise<Response> => {
    const key = request.headers.get("idempotency-key") ?? `none-${made.length}`;
    const sent = await request.text();
    const before = answers.get(key);
    if (before !== undefined && before.sent !== sent) {
      const errors = [{ field: "Idempotency-Key", message: "key was already used" }];
      return Response.json({ title: "used", errors }, { status: 422 });
    }
    const answer = before?.answer ?? make(JSON.parse(sent));
    if (before === undefined) made.push(answer);
    answers.set(key, { sent, answer });
    const replay = { "Idempotent-Replay": "true" };
    return Response.json(answer, { status: 201, headers: before === undefined ? {} : replay });
  };
  return { api, made };
}

/** Let `api` answer the requests to `path` that keep their connection. */
export async function serve(page: Page, path: RegExp, api: Api): Promise<void> {
  await page.route(path, async (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fallback();
    const answer = await api(
      new Request(request.url(), {
        method: request.method(),
        headers: await request.allHeaders(),
        body: request.postData(),
      }),
    );
    await route.fulfill({
      status: answer.status,
      headers: Object.fromEntries(answer.headers),
      body: await answer.text(),
    });
  });
}
