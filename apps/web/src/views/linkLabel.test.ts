import type { EntityMeta } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import { customerMeta, customerRecords } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { loadLinkLabel } from "./linkLabel.js";

const ENTITY = "test.Customer";

function caches(): {
  metaCache: Map<string, EntityMeta>;
  labelCache: Map<string, { label: string | null; at: number }>;
} {
  return { metaCache: new Map(), labelCache: new Map() };
}

describe("loadLinkLabel abort cache", () => {
  it("never caches an aborted lookup so the StrictMode retry refetches", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    const { metaCache, labelCache } = caches();

    // StrictMode's simulated unmount aborts the first lookup (issue #306).
    const aborted = new AbortController();
    aborted.abort();
    const first = await loadLinkLabel(ENTITY, metaCache, labelCache, "rec-1", aborted.signal);
    expect(first).toBeNull();
    expect(labelCache.has("rec-1")).toBe(false);

    // The retry (fresh controller, as the widget issues after an abort)
    // resolves the real title and caches it.
    const retry = new AbortController();
    const second = await loadLinkLabel(ENTITY, metaCache, labelCache, "rec-1", retry.signal);
    expect(second).toBe("Acme");
    expect(labelCache.get("rec-1")?.label).toBe("Acme");
  });

  it("still caches null for a genuinely unreadable record", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    const { metaCache, labelCache } = caches();

    const signal = new AbortController().signal;
    const result = await loadLinkLabel(ENTITY, metaCache, labelCache, "missing", signal);
    expect(result).toBeNull();
    expect(labelCache.get("missing")).toEqual(expect.objectContaining({ label: null }));
  });
});
