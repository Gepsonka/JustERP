import { beforeEach, describe, expect, it } from "vitest";
import { useSessionStore } from "../src/store/session.js";

beforeEach(() => {
  useSessionStore.setState({ tenantId: null, userId: null });
});

describe("useSessionStore", () => {
  it("starts signed out", () => {
    expect(useSessionStore.getState().tenantId).toBeNull();
    expect(useSessionStore.getState().userId).toBeNull();
  });

  it("sets and clears the session", () => {
    useSessionStore.getState().setSession({ tenantId: "tenant-1", userId: "user-1" });
    expect(useSessionStore.getState().tenantId).toBe("tenant-1");
    useSessionStore.getState().clearSession();
    expect(useSessionStore.getState().tenantId).toBeNull();
  });
});
