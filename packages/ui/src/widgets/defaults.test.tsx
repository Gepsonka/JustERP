// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { FieldDef } from "@justerp/engine";
import { FrontendRegistry, shouldShowField } from "@justerp/engine";
import { DataWidget } from "./DataWidget.js";
import { registerDefaultWidgets } from "./defaults.js";

/** Every data field type from ARCHITECTURE.md §7.2 must resolve a default. */
const TYPES = [
  "data",
  "text",
  "long_text",
  "rich_text",
  "int",
  "decimal",
  "currency",
  "percent",
  "quantity",
  "check",
  "date",
  "datetime",
  "time",
  "select",
  "multi_select",
  "link",
  "dynamic_link",
  "table",
  "attachment",
  "image",
  "json",
  "computed",
];

describe("registerDefaultWidgets", () => {
  it("resolves a default widget for every §7.2 data field type", () => {
    const registry = new FrontendRegistry();
    registerDefaultWidgets(registry);
    for (const type of TYPES) {
      expect(registry.resolveWidget("test.Customer", "field", type)).toBeDefined();
    }
  });

  it("maps representative types to the right component", () => {
    const registry = new FrontendRegistry();
    registerDefaultWidgets(registry);
    expect(registry.resolveWidget("test.Customer", "name", "data")).toBe(DataWidget);
  });
});

function MaybeVisible(props: {
  def: FieldDef;
  doc: Record<string, unknown>;
}): React.JSX.Element | null {
  if (!shouldShowField(props.def.depends_on, props.doc)) return null;
  return <DataWidget def={props.def} value="" onChange={vi.fn()} />;
}

describe("depends_on visibility", () => {
  const def: FieldDef = {
    name: "reason",
    type: "data",
    label: "Reason",
    depends_on: 'doc.status == "To Bill"',
  };

  it("hides the field when the expression is falsy", () => {
    render(<MaybeVisible def={def} doc={{ status: "Draft" }} />);
    expect(screen.queryByLabelText("Reason")).not.toBeInTheDocument();
  });

  it("shows the field when the expression is truthy", () => {
    render(<MaybeVisible def={def} doc={{ status: "To Bill" }} />);
    expect(screen.getByLabelText("Reason")).toBeInTheDocument();
  });

  it("shows fields without depends_on", () => {
    const plain: FieldDef = { name: "reason", type: "data", label: "Reason" };
    render(<MaybeVisible def={plain} doc={{}} />);
    expect(screen.getByLabelText("Reason")).toBeInTheDocument();
  });
});
