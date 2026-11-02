import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@justerp/engine", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@justerp/engine")>();
  return {
    ...mod,
    useSessionStore: {
      getState: () => ({ accessToken: "test-token" }),
    },
  };
});

const { fetchYearStatus, closePeriod, generatePeriods } = await import(
  "../src/accountingApi.js"
);

function stubFetch(handler: (url: string, init?: RequestInit) => unknown): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => ({
      status: 200,
      ok: true,
      headers: new Headers(),
      json: async () => handler(url, init),
    })),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("accountingApi closing calls", () => {
  it("fetches the year status from the status route", async () => {
    const seen: string[] = [];
    stubFetch((url) => {
      seen.push(url);
      return { id: "y", periods: [] };
    });
    const status = await fetchYearStatus("year-1");
    expect(seen).toEqual(["/api/v1/accounting/years/year-1/status"]);
    expect(status.id).toBe("y");
  });

  it("closes a period with POST and surfaces the server detail on failure", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, method: init?.method ?? "GET" });
        return {
          status: 400,
          ok: false,
          headers: new Headers(),
          json: async () => ({ detail: "close earlier periods first" }),
        };
      }),
    );
    await expect(closePeriod("period-9")).rejects.toThrow("close earlier periods first");
    expect(calls).toEqual([{ url: "/api/v1/accounting/periods/period-9/close", method: "POST" }]);
  });

  it("generates periods for the year", async () => {
    const seen: string[] = [];
    stubFetch((url) => {
      seen.push(url);
      return ["p1", "p2"];
    });
    const ids = await generatePeriods("year-1");
    expect(seen).toEqual(["/api/v1/accounting/periods/generate?fiscal_year=year-1"]);
    expect(ids).toEqual(["p1", "p2"]);
  });
});
