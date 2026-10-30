import { describe, expect, it } from "vitest";
import { parseRealtimeHint, realtimeChannelName } from "../src/realtime.js";

describe("realtimeChannelName", () => {
  it("scopes the channel to the tenant and entity", () => {
    expect(realtimeChannelName("tenant-1", "crm.Customer")).toBe("tenant:tenant-1:crm.Customer");
  });

  it("uses different channels per tenant", () => {
    expect(realtimeChannelName("tenant-a", "crm.Customer")).not.toBe(
      realtimeChannelName("tenant-b", "crm.Customer"),
    );
  });
});

describe("parseRealtimeHint", () => {
  const hint = { entity: "crm.Customer", id: "rec-1", version: 3, event: "updated" };

  it("accepts a well-formed hint", () => {
    expect(parseRealtimeHint(hint)).toEqual(hint);
  });

  it("ignores extra keys instead of forwarding them", () => {
    // A publisher must never smuggle field values through the hint path:
    // only the four hint fields come out, so refetch-through-API stays the
    // single path by which field values reach the browser.
    expect(parseRealtimeHint({ ...hint, customer_name: "Acme", secret_field: "leak" })).toEqual(
      hint,
    );
  });

  it("rejects payloads missing hint fields", () => {
    expect(parseRealtimeHint(null)).toBeNull();
    expect(parseRealtimeHint({ entity: "crm.Customer" })).toBeNull();
    expect(parseRealtimeHint({ ...hint, id: "" })).toBeNull();
    expect(parseRealtimeHint({ ...hint, version: 1.5 })).toBeNull();
    expect(parseRealtimeHint({ ...hint, event: "" })).toBeNull();
  });
});
