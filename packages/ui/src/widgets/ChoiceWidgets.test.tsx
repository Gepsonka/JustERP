// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { FieldDef } from "@justerp/engine";
import { MultiSelectWidget } from "./MultiSelectWidget.js";
import { SelectWidget } from "./SelectWidget.js";

const choices = [
  { value: "open", label: "Open" },
  { value: "closed", label: "Closed" },
];

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return { name: "status", type: "select", label: "Status", options: { choices }, ...overrides };
}

describe("SelectWidget", () => {
  it("lists the choices and writes back the pick", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<SelectWidget def={def()} value="open" onChange={onChange} />);
    const trigger = screen.getByRole("combobox", { name: "Status" });
    expect(trigger).toHaveTextContent("Open");
    await user.click(trigger);
    await user.click(await screen.findByRole("option", { name: "Closed" }));
    expect(onChange).toHaveBeenLastCalledWith("closed");
  });

  it("disables and announces errors", () => {
    const onChange = vi.fn();
    render(<SelectWidget def={def()} value={null} onChange={onChange} error="Pick one" disabled />);
    expect(screen.getByLabelText("Status")).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Pick one");
  });
});

describe("MultiSelectWidget", () => {
  function multiDef(overrides: Partial<FieldDef> = {}): FieldDef {
    return {
      name: "tags",
      type: "multi_select",
      label: "Tags",
      options: { choices: ["red", "blue"] },
      ...overrides,
    };
  }

  it("adds and removes options through the checkbox group", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<MultiSelectWidget def={multiDef()} value={["red"]} onChange={onChange} />);
    expect(screen.getByLabelText("red")).toBeChecked();
    await user.click(screen.getByLabelText("blue"));
    expect(onChange).toHaveBeenLastCalledWith(["red", "blue"]);
    await user.click(screen.getByLabelText("red"));
    expect(onChange).toHaveBeenLastCalledWith([]);
  });

  it("disables every option when locked and announces errors", () => {
    const onChange = vi.fn();
    render(
      <MultiSelectWidget
        def={multiDef()}
        value={[]}
        onChange={onChange}
        error="Pick one"
        readOnly
      />,
    );
    expect(screen.getByLabelText("red")).toBeDisabled();
    expect(screen.getByLabelText("blue")).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Pick one");
  });
});
