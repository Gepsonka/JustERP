import { ApiError } from "@justerp/engine";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchBalance, generatePeriods, listAccounts } from "../src/accountingApi.js";

afterEach(() => vi.unstubAllGlobals());

describe("a refusal that reaches the client as an error", () => {
  it.each([
    ["a report", () => fetchBalance("a-1")],
    ["a list", () => listAccounts()],
    ["a write", () => generatePeriods("y-1")],
  ])("says what happened on %s, not 'Network error'", async (_what, call) => {
    const moved = new ApiError(0, "Another account signed in: nothing was saved");
    vi.stubGlobal("fetch", () => Promise.reject(moved));
    await expect(call()).rejects.toBe(moved);
  });
});
