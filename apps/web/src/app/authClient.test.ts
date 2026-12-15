import { describe, expect, it } from "vitest";
import { fakeJwt } from "../test/msw/auth.js";
import { tokenExpiry, tokenHasTenant, tokenPayload } from "./authClient.js";

describe("access token helpers", () => {
  it("reads the payload, expiry and tenant of a token", () => {
    const token = fakeJwt({ exp: 2_000_000_000, tenant_id: "tenant-1", email: "a@example.com" });
    expect(tokenPayload(token)).toMatchObject({ tenant_id: "tenant-1", email: "a@example.com" });
    expect(tokenExpiry(token)).toBe(2_000_000_000_000);
    expect(tokenHasTenant(token)).toBe(true);
  });

  it("treats a token without tenant_id as tenantless", () => {
    expect(tokenHasTenant(fakeJwt({ roles: [] }))).toBe(false);
  });

  it("falls back for unreadable tokens", () => {
    expect(tokenPayload("not-a-jwt")).toEqual({});
    expect(tokenExpiry("not-a-jwt")).toBeGreaterThan(Date.now());
    expect(tokenHasTenant("not-a-jwt")).toBe(false);
  });
});
