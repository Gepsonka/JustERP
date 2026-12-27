import { afterEach, describe, expect, it, vi } from "vitest";

// The real store: the engine's request helper reads the token from it.
const { useSessionStore } = await import("@justerp/engine");
useSessionStore.setState({ accessToken: "test-token" });

const {
  downloadStatementCsv,
  fetchBalanceSheetStatement,
  fetchDrillDown,
  fetchProfitLossStatement,
  fetchTrialBalanceStatement,
  statementSearch,
} = await import("../src/accountingApi.js");

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("statement request parameters", () => {
  it("omits blank optional inputs and keeps a complete range", () => {
    expect(
      statementSearch({
        fiscalYear: "",
        fiscalPeriod: null,
        fromDate: " 2026-01-01 ",
        toDate: "2026-01-31",
        asOf: "",
        compare: "",
        periods: [],
      }),
    ).toBe("from_date=2026-01-01&to_date=2026-01-31");
    expect(statementSearch({ compare: "previous_period" })).toBe("compare=previous_period");
    expect(statementSearch({ periods: ["2026-01-01:2026-01-31", "2026-02-01:2026-02-28"] })).toBe(
      "periods=2026-01-01%3A2026-01-31&periods=2026-02-01%3A2026-02-28",
    );
  });

  it("builds trial balance, P&L and balance sheet URLs with the bearer token", async () => {
    const calls: { url: string; authorization: string | null }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        calls.push({ url, authorization: headers.get("authorization") });
        return {
          status: 200,
          ok: true,
          headers: new Headers(),
          json: async () => ({ rows: [] }),
        };
      }),
    );
    await fetchTrialBalanceStatement({ fromDate: "2026-01-01", toDate: "2026-01-31" });
    await fetchProfitLossStatement({
      fromDate: "2026-01-01",
      toDate: "2026-01-31",
      compare: "previous_year",
    });
    await fetchBalanceSheetStatement({ asOf: "2026-01-31" });
    expect(calls).toEqual([
      {
        url: "/api/v1/accounting/statements/trial_balance?from_date=2026-01-01&to_date=2026-01-31",
        authorization: "Bearer test-token",
      },
      {
        url:
          "/api/v1/accounting/statements/profit_loss?from_date=2026-01-01&to_date=2026-01-31" +
          "&compare=previous_year",
        authorization: "Bearer test-token",
      },
      {
        url: "/api/v1/accounting/statements/balance_sheet?as_of=2026-01-31",
        authorization: "Bearer test-token",
      },
    ]);
  });

  it("pages drill-down and omits blank range filters", async () => {
    const seen: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        seen.push(url);
        return { status: 200, ok: true, headers: new Headers(), json: async () => ({ items: [] }) };
      }),
    );
    await fetchDrillDown({ account: "acc-1", fromDate: "", toDate: null, limit: 25, offset: 50 });
    expect(seen).toEqual([
      "/api/v1/accounting/statements/drilldown?account=acc-1&limit=25&offset=50",
    ]);
  });

  it("downloads the CSV through a blob link", async () => {
    vi.useFakeTimers();
    const createObjectURL = vi.fn(() => "blob:statement");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { value: createObjectURL, configurable: true });
    Object.defineProperty(URL, "revokeObjectURL", { value: revokeObjectURL, configurable: true });
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    const seen: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        seen.push(url);
        return {
          status: 200,
          ok: true,
          headers: new Headers(),
          blob: async () => new Blob(["Code,Account\n1000,Assets\n"]),
        };
      }),
    );
    await downloadStatementCsv("profit_loss", {
      fromDate: "2026-01-01",
      toDate: "2026-01-31",
    });
    expect(seen).toEqual([
      "/api/v1/accounting/statements/profit_loss/export?from_date=2026-01-01&to_date=2026-01-31",
    ]);
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(click).toHaveBeenCalledOnce();
    // The browser may still be reading the file right after the click.
    expect(revokeObjectURL).not.toHaveBeenCalled();
    vi.runAllTimers();
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:statement");
    vi.useRealTimers();
  });
});

describe("statement control mapping", () => {
  it("maps each picker mode to the matching API query", async () => {
    const { queryFromControl, splitPeriods } = await import("../src/statements.js");
    const base = {
      from: "2026-01-01",
      to: "2026-01-31",
      asOf: "2026-02-28",
      compare: "" as const,
      selection: "dates" as const,
      fiscalYear: "fy26",
      fiscalPeriod: "period-jan",
      customPeriods: "2026-01-01:2026-01-31; 2026-02-01:2026-02-28",
    };
    expect(queryFromControl(base, "range")).toEqual({
      fromDate: "2026-01-01",
      toDate: "2026-01-31",
      compare: "",
    });
    expect(queryFromControl(base, "as_of")).toEqual({ asOf: "2026-02-28", compare: "" });
    expect(queryFromControl({ ...base, selection: "fiscal_year" }, "range")).toEqual({
      fiscalYear: "fy26",
      compare: "",
    });
    expect(queryFromControl({ ...base, selection: "fiscal_period" }, "range")).toEqual({
      fiscalPeriod: "period-jan",
      compare: "",
    });
    expect(queryFromControl({ ...base, selection: "custom" }, "range")).toEqual({
      periods: ["2026-01-01:2026-01-31", "2026-02-01:2026-02-28"],
    });
    expect(splitPeriods(" a , b\nc; ")).toEqual(["a", "b", "c"]);
  });

  it("adds exclude_closing only when the statement asks for it", async () => {
    const seen: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        seen.push(url);
        return { status: 200, ok: true, headers: new Headers(), json: async () => ({ items: [] }) };
      }),
    );
    await fetchDrillDown({ account: "acc-1", excludeClosing: true });
    expect(seen[0]).toContain("exclude_closing=true");
  });
});
