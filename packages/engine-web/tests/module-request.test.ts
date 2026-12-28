import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, createApiClient, moduleRouteError } from "../src/api-client.js";
import {
  callModuleRoute,
  connectModuleRequests,
  connectRecordPages,
  fetchModuleRoute,
  postOnce,
  readModuleFile,
  saveFile,
  sendModuleRequest,
} from "../src/module-request.js";
import { isAnswerMissing } from "../src/repeat-safe.js";
import { useSessionStore } from "../src/store/session.js";
import { useUiStore } from "../src/store/ui.js";

interface Sent {
  url: string;
  method: string;
  headers: Headers;
}

/** A server that answers each request with the next response. */
function serve(...responses: Response[]): Sent[] {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push({ url, method: init?.method ?? "GET", headers: new Headers(init?.headers) });
    return Promise.resolve(responses[sent.length - 1] ?? responses[responses.length - 1]);
  });
  return sent;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}

function jsonText(status: number, text: string): Response {
  return new Response(text, { status, headers: { "content-type": "application/json" } });
}

/** The headers and half the body arrive, then the connection breaks. */
function breaksOff(status: number): Response {
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('{"id":'));
      controller.error(new TypeError("network error"));
    },
  });
  return new Response(body, { status, headers: { "content-type": "application/json" } });
}

async function refusal(work: Promise<unknown>): Promise<ApiError> {
  const caught = await work.then(
    () => null,
    (error: unknown) => error,
  );
  expect(caught).toBeInstanceOf(ApiError);
  return caught as ApiError;
}

function signIn(token: string | null): void {
  useSessionStore.setState({ accessToken: token });
}

beforeEach(() => signIn("token-1"));

afterEach(() => {
  vi.unstubAllGlobals();
  signIn(null);
});

// Before anything connects a client: what module unit tests get.
describe("module requests on their own", () => {
  it("sends the session's token, and JSON headers with a JSON body", async () => {
    const sent = serve(json(201, { id: "order-1" }));
    await expect(
      callModuleRoute("/api/v1/sales/orders", { method: "POST", body: "{}" }),
    ).resolves.toEqual({ id: "order-1" });
    expect(sent[0]?.url).toBe("/api/v1/sales/orders");
    expect(sent[0]?.headers.get("authorization")).toBe("Bearer token-1");
    expect(sent[0]?.headers.get("content-type")).toBe("application/json");
  });

  it("leaves an upload's content type to the browser", async () => {
    const sent = serve(json(200, {}));
    await callModuleRoute("/api/v1/import_export/import/x", {
      method: "POST",
      body: new FormData(),
    });
    expect(sent[0]?.headers.has("content-type")).toBe(false);
  });

  it("reads the token at the time of each request", async () => {
    const sent = serve(json(200, {}), json(200, {}));
    await callModuleRoute("/api/v1/a");
    signIn("token-2");
    await callModuleRoute("/api/v1/a");
    expect(sent[1]?.headers.get("authorization")).toBe("Bearer token-2");
  });

  it.each([
    ["https://files.example/export.zip?X-Amz-Signature=secret"],
    ["//files.example/api"],
    ["/\\files.example/api"],
    ["/\t/files.example/api"],
    ["api/v1/relative"],
  ])("never sends the token to %j, and keeps the address out of the error", async (path) => {
    const sent = serve(json(200, {}));
    const caught = await sendModuleRequest(path).then(
      () => null,
      (error: unknown) => error as Error,
    );
    expect(caught?.message).toContain("own origin");
    expect(caught?.message).not.toContain("example");
    expect(sent).toEqual([]);
  });

  it("throws the server's detail rather than the problem's title", async () => {
    serve(json(409, { title: "Conflict", detail: "This link was already used" }));
    const error = await refusal(callModuleRoute("/api/v1/a"));
    expect(error.status).toBe(409);
    expect(error.message).toBe("This link was already used");
  });

  it("tells the shell and the caller that the company is suspended", async () => {
    signIn("token-1");
    const onTenantSuspended = vi.fn();
    const api = createApiClient({
      baseUrl: "",
      getToken: () => useSessionStore.getState().accessToken,
      onTenantSuspended,
    });
    serve(json(403, { type: "tenant_suspended", title: "Suspended", detail: "Ask them." }));
    const error = await moduleRouteError(await api.sendModuleRequest("/api/v1/a"));
    expect(error.message).toBe("Ask them.");
    expect(error.isTenantSuspended()).toBe(true);
    expect(onTenantSuspended).toHaveBeenCalledExactlyOnceWith("token-1");
  });

  it("shows the server's sentence first and adds the refused fields", async () => {
    serve(
      json(400, {
        title: "Invalid request",
        detail: "This run was already executed",
        errors: [{ field: "run", message: "execute once" }],
      }),
    );
    const error = await refusal(callModuleRoute("/api/v1/a"));
    expect(error.message).toBe("This run was already executed (run: execute once)");
    expect(error.detail).toBe("This run was already executed");
  });

  it("names the refused fields, and falls back to the title, then the status", async () => {
    serve(
      json(400, { title: "Invalid", errors: [{ field: "scope", message: "is required" }] }),
      json(400, { title: "Only accepted quotations convert" }),
      new Response("<html>", { status: 502 }),
      new Response("", { status: 413 }),
    );
    const invalid = await refusal(callModuleRoute("/api/v1/a"));
    expect(invalid.message).toBe("scope: is required");
    expect(invalid.fieldErrors).toHaveLength(1);
    expect((await refusal(callModuleRoute("/api/v1/a"))).message).toBe(
      "Only accepted quotations convert",
    );
    expect((await refusal(callModuleRoute("/api/v1/a"))).message).toBe("Request failed: 502");
    expect((await refusal(callModuleRoute("/api/v1/a"))).message).toBe("Request failed: 413");
  });

  it("answers an empty object for a success without JSON", async () => {
    // FastAPI names JSON as the type of a 204 as well.
    const headers = { "content-type": "application/json" };
    serve(new Response(null, { status: 204 }), new Response(null, { status: 204, headers }));
    await expect(callModuleRoute("/api/v1/a")).resolves.toEqual({});
    await expect(callModuleRoute("/api/v1/a")).resolves.toEqual({});
  });

  const BROKEN_ANSWERS: [string, () => Response][] = [
    ["breaks off as a stream", () => breaksOff(200)],
    ["ends too early", () => new Response('{"id": "ord', { status: 201 })],
    ["is empty where JSON was promised", () => jsonText(200, "")],
    ["is empty and names no type", () => new Response("", { status: 201 })],
    ["is a page of somebody else", () => new Response("<html>Sign in to the Wi-Fi</html>")],
    ["is a refusal that breaks off", () => breaksOff(409)],
    ["is half a refusal", () => jsonText(422, '{"title": "us')],
  ];

  it.each(BROKEN_ANSWERS)("does not take an answer for one that %s", async (_name, answer) => {
    serve(answer());
    const caught = await callModuleRoute("/api/v1/a", { method: "POST" }).then(
      () => null,
      (error: unknown) => error,
    );
    expect(caught).toBeInstanceOf(Error);
    expect(isAnswerMissing(caught)).toBe(true);
  });

  it("reads a download's bytes, name and type", async () => {
    serve(
      new Response("a;b", {
        headers: {
          "content-type": "text/csv",
          "content-disposition": 'attachment; filename="rows.csv"',
        },
      }),
    );
    const file = await readModuleFile(await fetchModuleRoute("/api/v1/a/export"));
    expect(file.filename).toBe("rows.csv");
    expect(file.contentType).toBe("text/csv");
    await expect(file.blob.text()).resolves.toBe("a;b");
  });
});

describe("module requests through the app's client", () => {
  function connect(renewed: string | null): () => number {
    const onUnauthorized = vi.fn();
    connectModuleRequests(
      createApiClient({
        baseUrl: "",
        getToken: () => useSessionStore.getState().accessToken,
        getLanguage: () => "hu",
        renewToken: () => Promise.resolve(renewed),
        onUnauthorized,
      }),
    );
    return () => onUnauthorized.mock.calls.length;
  }

  it("renews an expired token and sends the request again", async () => {
    const signOuts = connect("token-2");
    const sent = serve(json(401, {}), json(200, { ok: true }));
    await expect(callModuleRoute("/api/v1/a", { method: "POST" })).resolves.toEqual({ ok: true });
    expect(sent.map((request) => request.headers.get("authorization"))).toEqual([
      "Bearer token-1",
      "Bearer token-2",
    ]);
    expect(sent[0]?.headers.get("accept-language")).toBe("hu");
    expect(signOuts()).toBe(0);
  });

  it("signs out when the token cannot be renewed", async () => {
    const signOuts = connect(null);
    serve(json(401, { detail: "Token expired" }));
    const error = await refusal(callModuleRoute("/api/v1/a"));
    expect(error.status).toBe(401);
    expect(signOuts()).toBe(1);
  });
});

describe("postOnce", () => {
  const PATH = "/api/v1/sales/orders/1/make-invoice";

  /** A server that keeps answers by key, and loses the first `lost` of them on the way. */
  function creates(lost: number): unknown[] {
    const created: unknown[] = [];
    const stored = new Map<string, { body: unknown; id: number }>();
    vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
      const key = new Headers(init.headers).get("Idempotency-Key") ?? "";
      const before = stored.get(key);
      if (before !== undefined && before.body !== init.body) {
        const errors = [{ field: "Idempotency-Key", message: "used" }];
        return Promise.resolve(json(422, { title: "used", errors }));
      }
      if (before === undefined) {
        created.push(init.body);
        stored.set(key, { body: init.body, id: created.length });
      }
      lost -= 1;
      if (lost >= 0) return Promise.reject(new TypeError("Failed to fetch"));
      const answer = json(201, { id: stored.get(key)?.id });
      if (before !== undefined) answer.headers.set("Idempotent-Replay", "true");
      return Promise.resolve(answer);
    });
    return created;
  }

  beforeEach(() => vi.stubGlobal("document", { documentElement: { lang: "en" } }));
  afterEach(() => useUiStore.getState().clearToasts());

  it("creates once when the answer got lost, and again for the next wish", async () => {
    const created = creates(1);
    const refused = await refusal(postOnce(PATH, { lines: [1] }));
    expect(refused.message).toMatch(/not known whether this went through/);
    expect(await postOnce(PATH, { lines: [1] })).toEqual({ id: 1 });
    expect(created).toHaveLength(1);
    // They may have wanted a second one.
    expect(useUiStore.getState().toasts.map((item) => item.title)).toEqual([
      expect.stringMatching(/It was not done again/),
    ]);
    useUiStore.getState().clearToasts();

    expect(await postOnce(PATH, { lines: [1] })).toEqual({ id: 2 });
    expect(created).toHaveLength(2);
    expect(useUiStore.getState().toasts).toEqual([]);
  });

  it.each([
    ["breaks off", () => breaksOff(201)],
    ["ends too early", () => new Response('{"id":', { status: 201 })],
    ["is empty", () => new Response(null, { status: 201 })],
  ])("sends the same key again after an answer that %s", async (_name, broken) => {
    const sent = serve(broken(), json(201, { id: 1 }));
    const refused = await refusal(postOnce(PATH, { amount: "30" }));
    expect(refused.message).toMatch(/not known whether this went through/);
    expect(await postOnce(PATH, { amount: "30" })).toEqual({ id: 1 });
    const keys = sent.map((request) => request.headers.get("Idempotency-Key"));
    expect(keys[0]).not.toBeNull();
    expect(keys[1]).toBe(keys[0]);
  });

  it("still does not know after a 503 to the second attempt", async () => {
    const sent = serve(breaksOff(201), json(503, { title: "Try later" }), json(201, { id: 1 }));
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const refused = await refusal(postOnce(PATH, {}));
      expect(refused.message).toMatch(/not known whether this went through/);
    }
    await postOnce(PATH, {});
    expect(new Set(sent.map((request) => request.headers.get("Idempotency-Key"))).size).toBe(1);
  });

  it("answers with the first one when the content was changed after it, and says so", async () => {
    const created = creates(1);
    await refusal(postOnce(PATH, { lines: [1] }));
    expect(await postOnce(PATH, { lines: [1, 2] })).toEqual({ id: 1 });
    expect(created).toHaveLength(1);
    expect(useUiStore.getState().toasts.map((item) => item.title)).toEqual([
      expect.stringMatching(/first attempt had already gone through/),
    ]);
  });

  it("says once that it went through when the record is out of reach since", async () => {
    const detail = "This went through the first time.";
    const sent = serve(
      breaksOff(201),
      json(404, { title: "Not found", detail, details: { went_through: true } }),
      json(201, { id: 2 }),
    );
    await refusal(postOnce(PATH, {}));
    expect((await refusal(postOnce(PATH, {}))).message).toBe(detail);
    // Whoever knows that and presses again wants another one.
    expect(await postOnce(PATH, {})).toEqual({ id: 2 });
    const keys = sent.map((request) => request.headers.get("Idempotency-Key"));
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[0]);
  });

  describe("when the first answer is no longer kept", () => {
    const record = { entity: "test.Order", id: "rec-1" };
    const answerGone = () => json(410, { title: "Already done", details: { records: [record] } });
    const opened: unknown[] = [];
    beforeEach(() => connectRecordPages((ref) => opened.push(ref)));
    afterEach(() => {
      connectRecordPages(null);
      opened.length = 0;
    });

    it("opens what a module's route made, says so and starts anew", async () => {
      const sent = serve(breaksOff(201), answerGone(), json(201, { id: 2 }));
      await refusal(postOnce(PATH, {}));
      const refused = await refusal(postOnce(PATH, {}));
      expect(refused.message).toMatch(/^This was saved at the first attempt/);
      expect(opened).toEqual([record]);
      expect(useUiStore.getState().toasts.map((item) => item.title)).toEqual([refused.message]);
      expect(await postOnce(PATH, {})).toEqual({ id: 2 });
      const keys = sent.map((request) => request.headers.get("Idempotency-Key"));
      expect(keys[1]).toBe(keys[0]);
      expect(keys[2]).not.toBe(keys[0]);
    });

    it("gives the record that the generic route made", async () => {
      const path = "/api/v1/resource/test.Order";
      const sent = serve(breaksOff(201), answerGone(), json(200, { id: "rec-1", title: null }));
      await refusal(postOnce(path, { title: "x" }));
      expect(await postOnce(path, { title: "x" })).toEqual({ id: "rec-1", title: null });
      expect(sent[2]).toMatchObject({ url: `${path}/rec-1`, method: "GET" });
      expect(useUiStore.getState().toasts).toHaveLength(1);
      expect(opened).toEqual([]);
    });
  });

  it("keeps the attempts of two users apart", async () => {
    const created = creates(1);
    await refusal(postOnce(PATH, {}));
    useSessionStore.setState({ userId: "user-2" });
    await postOnce(PATH, {});
    useSessionStore.setState({ userId: null });
    expect(created).toHaveLength(2);
    await postOnce(PATH, {});
    expect(created).toHaveLength(2);
  });

  it("says that somebody else was saving when both attempts collided", async () => {
    serve(json(409, { title: "x", details: { retryable: true } }));
    const refused = await refusal(postOnce(PATH, {}));
    expect(refused.message).toMatch(/^Somebody else was saving at the same moment/);
  });
});

describe("saveFile", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("keeps the address until the browser has read the file, then gives it back", () => {
    vi.useFakeTimers();
    const clicked: string[] = [];
    const anchor = { href: "", download: "", remove: vi.fn(), click: () => undefined };
    anchor.click = () => void clicked.push(`${anchor.download} ${anchor.href}`);
    vi.stubGlobal("document", { createElement: () => anchor, body: { appendChild: vi.fn() } });
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:1");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockReturnValue();

    saveFile(new Blob(["a"]), "a.csv");
    expect(clicked).toEqual(["a.csv blob:1"]);
    vi.advanceTimersByTime(10_000);
    expect(revoke).not.toHaveBeenCalled();
    vi.advanceTimersByTime(60_000);
    expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:1");
  });
});
