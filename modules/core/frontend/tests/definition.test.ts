import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("core frontend module", () => {
  it("registers the webhook admin UI under the core name", () => {
    expect(definition.name).toBe("core");
    expect(definition.widgets ?? {}).toEqual({
      "core.WebhookSubscription.event_types": expect.any(Function),
    });
    expect(definition.slots ?? {}).toEqual({
      "core.WebhookSubscription.form.footer": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
