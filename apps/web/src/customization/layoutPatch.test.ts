import type { LayoutNode } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import {
  applyDraftToLayout,
  buildOperations,
  createDraft,
  isDirty,
  moveField,
  moveFieldVertical,
  moveSection,
  resetDraft,
  setFieldHidden,
  setFieldLabel,
} from "./layoutPatch.js";

const section = (id: string, fieldIds: string[]): LayoutNode => ({
  section: { id, label: id },
  children: fieldIds.map((elementId) => ({
    field: { id: elementId, field: elementId.replace(/^f_/, "") },
  })),
});

const layout = (): LayoutNode[] => [
  section("sec_main", ["f_widget_name", "f_email", "f_phone"]),
  section("sec_extra", ["f_status"]),
];

const labels: Record<string, string> = {
  widget_name: "Widget",
  email: "Email",
  phone: "Phone",
  status: "Status",
};

const draftOf = () => createDraft(layout(), (name) => labels[name] ?? name);

/** The engine semantics the ops rely on: remove-then-insert at the index. */
function applyMove(ids: string[], ref: string, target: string, position: unknown): string[] {
  const next = ids.filter((id) => id !== ref);
  if (position === "before" || position === "after") {
    const anchor = next.indexOf(target);
    next.splice(position === "before" ? anchor : anchor + 1, 0, ref);
    return next;
  }
  next.splice(position as number, 0, ref);
  return next;
}

function orderAfter(
  operations: { op: string; ref: string; target?: string; position?: unknown }[],
): string[] {
  let ids = ["f_widget_name", "f_email", "f_phone"];
  for (const op of operations) {
    if (op.op !== "move" || op.target !== "sec_main") continue;
    ids = applyMove(ids, op.ref, op.target, op.position);
  }
  return ids;
}

describe("layoutPatch", () => {
  it("starts clean with no operations", () => {
    const draft = draftOf();
    expect(buildOperations(draft)).toEqual([]);
    expect(isDirty(draft)).toBe(false);
  });

  it("moves a field within its section", () => {
    const draft = moveField(draftOf(), "f_phone", "sec_main", 0);
    const operations = buildOperations(draft);
    expect(operations).toEqual([{ op: "move", ref: "f_phone", target: "sec_main", position: 0 }]);
    expect(orderAfter(operations)).toEqual(["f_phone", "f_widget_name", "f_email"]);
  });

  it("moves a field to another section by index", () => {
    const draft = moveField(draftOf(), "f_email", "sec_extra", 0);
    expect(buildOperations(draft)).toEqual([
      { op: "move", ref: "f_email", target: "sec_extra", position: 0 },
    ]);
    const preview = applyDraftToLayout(layout(), draft);
    const extra = preview.find(
      (node): node is { section: { id: string }; children?: LayoutNode[] } =>
        "section" in node && node.section.id === "sec_extra",
    );
    expect(extra?.children?.map((child) => ("field" in child ? child.field.id : ""))).toEqual([
      "f_email",
      "f_status",
    ]);
  });

  it("moves a field vertically with the keyboard helper", () => {
    const draft = moveFieldVertical(draftOf(), "f_widget_name", 1);
    // Either single move reaches [email, widget, phone]; the builder moves
    // the sibling, which also fixes the departure position in one op.
    const operations = buildOperations(draft);
    expect(operations).toEqual([{ op: "move", ref: "f_email", target: "sec_main", position: 0 }]);
    expect(orderAfter(operations)).toEqual(["f_email", "f_widget_name", "f_phone"]);
  });

  it("hides a field and unhides it back to a no-op", () => {
    const hidden = setFieldHidden(draftOf(), "f_phone", true);
    expect(buildOperations(hidden)).toEqual([{ op: "hide", ref: "f_phone" }]);
    expect(isDirty(hidden)).toBe(true);
    const restored = setFieldHidden(hidden, "f_phone", false);
    expect(buildOperations(restored)).toEqual([]);
  });

  it("renames a field and restores the base label to a no-op", () => {
    const renamed = setFieldLabel(draftOf(), "f_email", "Work email");
    expect(buildOperations(renamed)).toEqual([
      { op: "set_props", ref: "f_email", props: { label: "Work email" } },
    ]);
    const preview = applyDraftToLayout(layout(), renamed);
    const main = preview.find(
      (node): node is { section: { id: string }; children?: LayoutNode[] } =>
        "section" in node && node.section.id === "sec_main",
    );
    const email = main?.children?.find((child) => "field" in child && child.field.id === "f_email");
    expect(email !== undefined && "field" in email ? email.field.label : undefined).toBe(
      "Work email",
    );
    expect(buildOperations(setFieldLabel(renamed, "f_email", "Email"))).toEqual([]);
    expect(buildOperations(setFieldLabel(renamed, "f_email", "  "))).toEqual([]);
  });

  it("reorders sections with sibling-relative moves", () => {
    const draft = moveSection(draftOf(), "sec_extra", -1);
    expect(buildOperations(draft)).toEqual([
      { op: "move", ref: "sec_extra", target: "sec_main", position: "before" },
    ]);
  });

  it("combines a move, a hide and a rename in application order", () => {
    let draft = draftOf();
    draft = moveField(draft, "f_phone", "sec_extra", 1);
    draft = setFieldHidden(draft, "f_status", true);
    draft = setFieldLabel(draft, "f_email", "Work email");
    expect(buildOperations(draft)).toEqual([
      { op: "move", ref: "f_phone", target: "sec_extra", position: 1 },
      { op: "set_props", ref: "f_email", props: { label: "Work email" } },
      { op: "hide", ref: "f_status" },
    ]);
  });

  it("reset drops every unsaved change", () => {
    let draft = draftOf();
    draft = moveField(draft, "f_phone", "sec_extra", 0);
    draft = setFieldHidden(draft, "f_status", true);
    draft = setFieldLabel(draft, "f_email", "Work email");
    draft = moveSection(draft, "sec_extra", -1);
    expect(isDirty(draft)).toBe(true);
    const clean = resetDraft(draft);
    expect(buildOperations(clean)).toEqual([]);
    expect(isDirty(clean)).toBe(false);
    expect(applyDraftToLayout(layout(), clean)).toEqual(layout());
  });
});
