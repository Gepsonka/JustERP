import { describe, expect, it, vi } from "vitest";
import {
  callModuleRoute,
  problemMessage,
  recordDocField,
  recordDocLines,
} from "../src/record-actions.js";
import { useSessionStore } from "../src/store/session.js";

describe("problemMessage", () => {
  it("prefers the server title over the fallback", () => {
    expect(problemMessage({ title: "Only accepted quotations convert" }, "fallback")).toBe(
      "Only accepted quotations convert",
    );
  });

  it("prefers the server's explanation over the title of the error", () => {
    const body = { title: "Invalid request", detail: "SINV-1 was booked in USD." };
    expect(problemMessage(body, "fallback")).toBe("SINV-1 was booked in USD.");
    expect(problemMessage({ ...body, detail: "" }, "fallback")).toBe("Invalid request");
  });

  it("falls back when the body carries no message", () => {
    expect(problemMessage({}, "fallback")).toBe("fallback");
    expect(problemMessage({ title: 42 }, "fallback")).toBe("fallback");
  });
});

describe("recordDocField / recordDocLines", () => {
  it("reads string fields and child-table rows", () => {
    const doc = { status: "Accepted", lines: [{ id: "l1", qty: "3" }, "nope"] };
    expect(recordDocField(doc, "status")).toBe("Accepted");
    expect(recordDocField(doc, "missing")).toBeNull();
    expect(recordDocField(null, "status")).toBeNull();
    expect(recordDocLines(doc, "lines")).toEqual([{ id: "l1", qty: "3" }]);
    expect(recordDocLines(doc, "status")).toEqual([]);
  });
});

describe("callModuleRoute", () => {
  function stubFetch(status: number, body: unknown): string[] {
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        calls.push(`${init?.method ?? "GET"} ${url} auth=${headers.get("authorization")}`);
        return Promise.resolve({
          ok: status >= 200 && status < 300,
          status,
          json: () => Promise.resolve(body),
        });
      }),
    );
    return calls;
  }

  it("sends the session token and returns the parsed body", async () => {
    useSessionStore.setState({ accessToken: "token-123" });
    const calls = stubFetch(201, { id: "order-1" });
    const created = await callModuleRoute<{ id: string }>("/api/v1/sales/quotations/q/make-order", {
      method: "POST",
      body: "{}",
    });
    expect(created).toEqual({ id: "order-1" });
    expect(calls).toEqual(["POST /api/v1/sales/quotations/q/make-order auth=Bearer token-123"]);
    useSessionStore.setState({ accessToken: null });
    vi.unstubAllGlobals();
  });

  it("throws the server title on failure", async () => {
    stubFetch(400, { title: "Only accepted quotations convert" });
    await expect(callModuleRoute("/api/v1/sales/quotations/q/make-order")).rejects.toThrow(
      "Only accepted quotations convert",
    );
    vi.unstubAllGlobals();
  });
});
