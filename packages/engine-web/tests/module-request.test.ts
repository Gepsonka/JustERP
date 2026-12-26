import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, createApiClient } from "../src/api-client.js";
import {
  callModuleRoute,
  connectModuleRequests,
  fetchModuleRoute,
  readModuleFile,
  sendModuleRequest,
} from "../src/module-request.js";
import { useSessionStore } from "../src/store/session.js";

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
    );
    const invalid = await refusal(callModuleRoute("/api/v1/a"));
    expect(invalid.message).toBe("scope: is required");
    expect(invalid.fieldErrors).toHaveLength(1);
    expect((await refusal(callModuleRoute("/api/v1/a"))).message).toBe(
      "Only accepted quotations convert",
    );
    expect((await refusal(callModuleRoute("/api/v1/a"))).message).toBe("Request failed: 502");
  });

  it("answers an empty object for a success without JSON", async () => {
    serve(new Response(null, { status: 204 }));
    await expect(callModuleRoute("/api/v1/a")).resolves.toEqual({});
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
