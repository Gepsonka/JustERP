import { describe, expect, it } from "vitest";
import definition from "../src/index.js";

describe("webhooks frontend module", () => {
  it("registers the webhook admin UI under the webhooks name", () => {
    expect(definition.name).toBe("webhooks");
    expect(definition.widgets ?? {}).toEqual({
      "webhooks.WebhookSubscription.event_types": expect.any(Function),
    });
    expect(definition.slots ?? {}).toEqual({
      "webhooks.WebhookSubscription.form.footer": expect.any(Function),
    });
    expect(definition.routes ?? []).toEqual([]);
    expect(definition.actions ?? []).toEqual([]);
    expect(definition.navigation ?? []).toEqual([]);
  });
});
