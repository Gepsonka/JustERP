import { describe, expect, it } from "vitest";
import { shouldShowField } from "../src/depends.js";

describe("shouldShowField", () => {
  it("shows fields without a depends_on expression", () => {
    expect(shouldShowField(null, {})).toBe(true);
    expect(shouldShowField(undefined, {})).toBe(true);
    expect(shouldShowField("", {})).toBe(true);
    expect(shouldShowField("   ", {})).toBe(true);
  });

  it("hides the field when the expression is falsy", () => {
    const doc = { status: "Draft" };
    expect(shouldShowField("doc.status == 'To Bill'", doc)).toBe(false);
  });

  it("shows the field when the expression is truthy", () => {
    const doc = { status: "To Bill", total: 120 };
    expect(shouldShowField("doc.status == 'To Bill'", doc)).toBe(true);
    expect(shouldShowField("doc.total > 100", doc)).toBe(true);
  });

  it("evaluates against user and today as well as doc", () => {
    const doc = { owner: "u1" };
    expect(shouldShowField("doc.owner == user.id", doc, { user: { id: "u1" } })).toBe(true);
    expect(shouldShowField("doc.owner == user.id", doc, { user: { id: "u2" } })).toBe(false);
  });

  it("fails open on invalid expressions instead of hiding data entry", () => {
    expect(shouldShowField("doc.status ==", { status: "x" })).toBe(true);
    expect(shouldShowField("bogus.fn(doc.x)", { x: 1 })).toBe(true);
  });
});
