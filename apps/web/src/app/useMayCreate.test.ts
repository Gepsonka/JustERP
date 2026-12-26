import { useMayCreate, useSessionStore } from "@justerp/engine";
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
