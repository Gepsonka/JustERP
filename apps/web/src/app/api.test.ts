import { callModuleRoute, useSessionStore } from "@justerp/engine";
import { afterEach, describe, expect, it, vi } from "vitest";
import { connectSession, getApi } from "./api.js";

afterEach(() => {
  vi.unstubAllGlobals();
  useSessionStore.getState().clearSession();
});

describe("module requests in the app", () => {
  // Issue #468: module pages share what the app's own client does about a token.
  it("renews a refused token the way the app's pages do", async () => {
    useSessionStore.getState().setSession({ tenantId: "t", userId: "u", accessToken: "expired" });
    const renewToken = vi.fn(() => Promise.resolve("fresh"));
    connectSession({
      renewToken,
      keepsPage: () => true,
      tenantSuspended: () => undefined,
      whenReopened: () => Promise.resolve(false),
    });
    const sent: (string | null)[] = [];
    vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
      const authorization = new Headers(init?.headers).get("authorization");
      sent.push(authorization);
      return Promise.resolve(
        Response.json({}, { status: authorization === "Bearer fresh" ? 200 : 401 }),
      );
    });

    getApi();
    await expect(callModuleRoute("/api/v1/m/x")).resolves.toEqual({});

    expect(sent).toEqual(["Bearer expired", "Bearer fresh"]);
    expect(renewToken).toHaveBeenCalledWith("expired", false);
  });
});
