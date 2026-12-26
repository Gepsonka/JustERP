import { describe, expect, it, } from "vitest";
import {
  problemMessage,
  recordDocField,
  recordDocLines,
} from "../src/record-actions.js";

describe("problemMessage", () => {
  it("prefers the server title over the fallback", () => {
    expect(problemMessage({ title: "Only accepted quotations convert" }, "fallback")).toBe(
      "Only accepted quotations convert",
    );
  });

  it("falls back when the body carries no message", () => {
    expect(problemMessage({}, "fallback")).toBe("fallback");
    expect(problemMessage({ title: 42 }, "fallback")).toBe("fallback");
  });
});

describe("recordDocField / recordDocLines", () => {
  it("reads string fields and child-table rows", () => {
    const doc = { status: "Accepted", lines: [{ id: "l1", qty: "3" }, "nope"] };
    expect(recordDocField(doc, "status")).toBe("Accepted");
    expect(recordDocField(doc, "missing")).toBeNull();
    expect(recordDocField(null, "status")).toBeNull();
    expect(recordDocLines(doc, "lines")).toEqual([{ id: "l1", qty: "3" }]);
    expect(recordDocLines(doc, "status")).toEqual([]);
  });
});
