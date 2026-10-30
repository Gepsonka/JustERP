// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { FieldDef } from "@justerp/engine";
import { DataWidget } from "./DataWidget.js";
import { RichTextWidget } from "./RichTextWidget.js";
import { TextWidget } from "./TextWidget.js";

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return { name: "notes", type: "data", label: "Notes", ...overrides };
}

/** Stateful harness: proves onChange round-trips back into the widget. */
function DataHarness({
  initial = "",
  onChange,
}: {
  initial?: string;
  onChange: (value: unknown) => void;
}) {
  const [value, setValue] = useState(initial);
  return (
    <DataWidget
      def={def()}
      value={value}
      onChange={(next) => {
        onChange(next);
        setValue(typeof next === "string" ? next : "");
      }}
    />
  );
}

describe("DataWidget", () => {
  it("ties the label to the input and writes back typed text", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<DataHarness onChange={onChange} />);
    const input = screen.getByLabelText("Notes");
    await user.type(input, "hi");
    expect(onChange).toHaveBeenLastCalledWith("hi");
    expect(input).toHaveValue("hi");
  });

  it("marks required fields with an asterisk and shows help and error text", () => {
    const onChange = vi.fn();
    render(
      <DataWidget
        def={def({ required: true, options: { help: "Short name" } })}
        value=""
        onChange={onChange}
        error="Required"
      />,
    );
    expect(screen.getByText("*", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("Short name")).toBeInTheDocument();
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Required");
    expect(screen.getByLabelText(/Notes/)).toHaveClass("border-destructive");
  });

  it("disables the input for readOnly, disabled and field-level read_only", () => {
    const onChange = vi.fn();
    const { rerender } = render(<DataWidget def={def()} value="x" onChange={onChange} readOnly />);
    expect(screen.getByLabelText("Notes")).toBeDisabled();
    rerender(<DataWidget def={def()} value="x" onChange={onChange} disabled />);
    expect(screen.getByLabelText("Notes")).toBeDisabled();
    rerender(<DataWidget def={def({ read_only: true })} value="x" onChange={onChange} />);
    expect(screen.getByLabelText("Notes")).toBeDisabled();
  });
});

function TextHarness({ onChange }: { onChange: (value: unknown) => void }) {
  const [value, setValue] = useState("");
  return (
    <TextWidget
      def={def({ type: "long_text" })}
      value={value}
      onChange={(next) => {
        onChange(next);
        setValue(typeof next === "string" ? next : "");
      }}
    />
  );
}

describe("TextWidget", () => {
  it("renders a textarea and writes back multiline text", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<TextHarness onChange={onChange} />);
    const area = screen.getByLabelText("Notes");
    expect(area.tagName).toBe("TEXTAREA");
    await user.type(area, "line one");
    expect(onChange).toHaveBeenLastCalledWith("line one");
    expect(area).toHaveValue("line one");
  });

  it("shows the error message and disables when locked", () => {
    const onChange = vi.fn();
    render(<TextWidget def={def()} value="x" onChange={onChange} error="Too long" disabled />);
    expect(screen.getByRole("alert")).toHaveTextContent("Too long");
    expect(screen.getByLabelText("Notes")).toBeDisabled();
  });
});

function RichTextHarness({ onChange }: { onChange: (value: unknown) => void }) {
  const [value, setValue] = useState("");
  return (
    <RichTextWidget
      def={def({ type: "rich_text" })}
      value={value}
      onChange={(next) => {
        onChange(next);
        setValue(typeof next === "string" ? next : "");
      }}
    />
  );
}

describe("RichTextWidget", () => {
  it("edits raw markup in a textarea", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<RichTextHarness onChange={onChange} />);
    await user.type(screen.getByLabelText("Notes"), "<b>bold</b>");
    expect(onChange).toHaveBeenLastCalledWith("<b>bold</b>");
  });

  it("previews formatted text and strips scripts when locked", () => {
    const onChange = vi.fn();
    render(
      <RichTextWidget
        def={def({ type: "rich_text" })}
        value="<b>bold</b>"
        onChange={onChange}
        readOnly
      />,
    );
    expect(screen.getByText("bold").tagName).toBe("STRONG");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("does not execute embedded scripts in the preview", () => {
    const onChange = vi.fn();
    const { container } = render(
      <RichTextWidget
        def={def({ type: "rich_text" })}
        value='<img src=x onerror="window.hacked=true">'
        onChange={onChange}
        readOnly
      />,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
  });

  it("announces validation errors", () => {
    const onChange = vi.fn();
    render(
      <RichTextWidget
        def={def({ type: "rich_text" })}
        value=""
        onChange={onChange}
        error="Bad markup"
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Bad markup");
  });
});
