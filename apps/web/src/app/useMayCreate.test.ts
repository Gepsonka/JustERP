import { useMayCreate, useMayDelete, useMayRead, useSessionStore } from "@justerp/engine";
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => {
  vi.unstubAllGlobals();
  useSessionStore.getState().clearSession();
});

describe("useMayCreate", () => {
  it("asks again for another tenant, and offers nothing until it has answered", async () => {
    const answers = [true, false];
    const asked = vi.fn(() =>
      Promise.resolve(Response.json({ caller_rights: { create: answers.shift() } })),
    );
    vi.stubGlobal("fetch", asked);
    useSessionStore.setState({ tenantId: "tenant-1", accessToken: "token" });
    const { result } = renderHook(() => useMayCreate("t.Invoice"));
    await waitFor(() => expect(result.current).toBe(true));
    useSessionStore.setState({ tenantId: "tenant-2" });
    await waitFor(() => expect(result.current).toBe(false));
    await waitFor(() => expect(asked).toHaveBeenCalledTimes(2));
    expect(result.current).toBe(false);
  });
});

describe("useMayDelete", () => {
  it.each([true, false])("says what the server says: %s", async (may) => {
    const asked = vi.fn(() =>
      Promise.resolve(Response.json({ caller_rights: { create: true, delete: may } })),
    );
    vi.stubGlobal("fetch", asked);
    const { result } = renderHook(() => [useMayDelete("t.Invoice"), useMayCreate("t.Invoice")]);
    expect(result.current).toEqual([false, false]);
    await waitFor(() => expect(result.current).toEqual([may, true]));
  });
});

describe("useMayRead", () => {
  it("says yes to a reader who may not create", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(Response.json({ caller_rights: { create: false } }))),
    );
    const { result } = renderHook(() => useMayRead("t.Report"));
    expect(result.current).toBe(false);
    await waitFor(() => expect(result.current).toBe(true));
  });

  it("says no when the server refuses the record type", async () => {
    const asked = vi.fn(() =>
      Promise.resolve(Response.json({ title: "Forbidden" }, { status: 403 })),
    );
    vi.stubGlobal("fetch", asked);
    const { result } = renderHook(() => useMayRead("t.Report"));
    await waitFor(() => expect(asked).toHaveBeenCalled());
    await Promise.resolve();
    expect(result.current).toBe(false);
  });
});
