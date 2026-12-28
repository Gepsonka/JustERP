// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ComputedWidget } from "./ComputedWidget.js";
import { JsonWidget } from "./JsonWidget.js";

describe("JsonWidget", () => {
  function def(): FieldDef {
    return { name: "meta", type: "json", label: "Meta" };
  }

  it("parses valid JSON and writes back the value", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<JsonWidget def={def()} value={{ a: 1 }} onChange={onChange} />);
    const area = screen.getByLabelText("Meta");
    await user.clear(area);
    // Braces are escaped: user-event parses {…} as special keys.
    await user.type(area, '{{"b":2}}');
    expect(onChange).toHaveBeenLastCalledWith({ b: 2 });
  });

  it("keeps invalid JSON local and explains the problem", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<JsonWidget def={def()} value={{ a: 1 }} onChange={onChange} />);
    await user.clear(screen.getByLabelText("Meta"));
    await user.type(screen.getByLabelText("Meta"), "{{oops}}");
    // Only the clear propagated (as null); the invalid text stays local.
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenLastCalledWith(null);
    expect(screen.getByRole("alert")).toHaveTextContent("Invalid JSON");
  });

  it("clears to null on empty text", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<JsonWidget def={def()} value={{ a: 1 }} onChange={onChange} />);
    await user.clear(screen.getByLabelText("Meta"));
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("shows formatted JSON that cannot be changed when locked", () => {
    const onChange = vi.fn();
    render(<JsonWidget def={def()} value={{ a: 1 }} onChange={onChange} readOnly />);
    expect(screen.getByLabelText("Meta")).toHaveValue('{\n  "a": 1\n}');
    expect(screen.getByLabelText("Meta")).toHaveAttribute("readonly");
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe("ComputedWidget", () => {
  function def(): FieldDef {
    return { name: "total", type: "computed", label: "Total" };
  }

  it("displays text, numbers and stringified objects without editing", () => {
    const onChange = vi.fn();
    const { rerender } = render(<ComputedWidget def={def()} value="abc" onChange={onChange} />);
    expect(screen.getByLabelText("Total")).toHaveValue("abc");
    rerender(<ComputedWidget def={def()} value={42} onChange={onChange} />);
    expect(screen.getByLabelText("Total")).toHaveValue("42");
    rerender(<ComputedWidget def={def()} value={{ sum: 1 }} onChange={onChange} />);
    expect(screen.getByLabelText("Total")).toHaveValue('{"sum":1}');
    expect(screen.getByLabelText("Total")).toHaveAttribute("readonly");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("shows a dash for empty values and announces errors", () => {
    const onChange = vi.fn();
    render(<ComputedWidget def={def()} value={null} onChange={onChange} error="Stale" />);
    expect(screen.getByLabelText("Total")).toHaveValue("");
    expect(screen.getByPlaceholderText("—")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Stale");
  });
});
