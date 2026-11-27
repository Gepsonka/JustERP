import { describe, expect, it } from "vitest";
import type { Document, EntityMeta } from "@justerp/engine";
import { documentValues, submitPayload } from "./useDocumentActions.js";

const meta = {
  key: "test.Doc",
  module: "test",
  table: "test.doc",
  label: "Doc",
  metadata_version: 1,
  fields: [
    { name: "editable", type: "data" },
    { name: "total", type: "currency", read_only: true },
    { name: "breakdown", type: "table", read_only: true },
    { name: "computed", type: "computed" },
  ],
  views: {},
} as unknown as EntityMeta;

const doc = {
  id: "doc-1",
  editable: "yes",
  total: "10.00",
  breakdown: [{ tax_code: "HU-27" }],
  computed: "server",
  version: 1,
} as unknown as Document;

describe("documentValues", () => {
  it("keeps read-only stored values for display but never submits them", () => {
    const values = documentValues(meta, doc);
    expect(values["total"]).toBe("10.00");
    expect(values["breakdown"]).toEqual([{ tax_code: "HU-27" }]);
    expect(values["computed"]).toBeUndefined();
    expect(submitPayload(meta, values)).toEqual({ editable: "yes" });
  });
});
