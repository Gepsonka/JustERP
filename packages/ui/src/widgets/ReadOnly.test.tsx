// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef, WidgetComponent } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { CheckWidget } from "./CheckWidget.js";
import { ComputedWidget } from "./ComputedWidget.js";
import { DataWidget } from "./DataWidget.js";
import { DateTimeWidget, DateWidget, formatDateTime, TimeWidget } from "./DateWidgets.js";
import { DynamicLinkWidget } from "./DynamicLinkWidget.js";
import { IntWidget } from "./IntWidget.js";
import { JsonWidget } from "./JsonWidget.js";
import { LinkWidget } from "./LinkWidget.js";
import { MultiSelectWidget } from "./MultiSelectWidget.js";
import { CurrencyWidget } from "./NumberWidget.js";
import { RichTextWidget } from "./RichTextWidget.js";
import { SelectWidget } from "./SelectWidget.js";
import { TextWidget } from "./TextWidget.js";

const LINK = {
  loadLabel: () => Promise.resolve("Acme Kft."),
  loadLabelTarget: () => Promise.resolve("Acme Kft."),
};

const MOMENT = "2025-02-14T09:30:00+00:00";

/** Each type with a value, and what somebody reads and copies. */
const TEXTS: [string, WidgetComponent, unknown, string, Partial<FieldDef>?][] = [
  ["data", DataWidget, "Main street 1", "Main street 1"],
  ["text", TextWidget, "one\ntwo", "one\ntwo"],
  ["int", IntWidget, 12345, "12,345"],
  ["currency", CurrencyWidget, "1234.5", "$1,234.50", { options: { currency: "USD" } }],
  ["date", DateWidget, "2025-02-14", "02/14/2025"],
  ["datetime", DateTimeWidget, MOMENT, formatDateTime(MOMENT, "en")],
  ["time", TimeWidget, "09:30", "09:30"],
  ["json", JsonWidget, { a: 1 }, '{\n  "a": 1\n}'],
  ["computed", ComputedWidget, "sum", "sum"],
  [
    "select",
    SelectWidget,
    "open",
    "Still open",
    { options: { choices: [{ value: "open", label: "Still open" }] } },
  ],
  ["link", LinkWidget, "id-1", "Acme Kft."],
  ["dynamic_link", DynamicLinkWidget, { target: "test.Customer", id: "id-1" }, "Acme Kft."],
];

describe("a field that may be read but not changed", () => {
  it.each(TEXTS)(
    "%s: Tab reaches it, its text can be selected, and typing changes nothing",
    async (type, Widget, value, text, more) => {
      const user = userEvent.setup();
      const onChange = vi.fn();
      const def = { name: "field", type, label: "Field", ...more } as FieldDef;
      render(<Widget def={def} value={value} onChange={onChange} readOnly locale="en" {...LINK} />);
      await user.tab();
      const field = screen.getByRole("textbox", { name: "Field" });
      expect(field).toHaveFocus();
      await vi.waitFor(() => expect(field).toHaveValue(text));
      expect(field).toHaveAttribute("readonly");
      expect(field).toBeEnabled();
      await user.tripleClick(field);
      expect((field as HTMLInputElement).selectionEnd).toBeGreaterThan(0);
      await user.keyboard("x{Backspace}{Delete}{Enter}");
      expect(field).toHaveValue(text);
      expect(onChange).not.toHaveBeenCalled();
    },
  );

  it("the field's own setting does the same as that of the document", () => {
    render(
      <DataWidget
        def={{ name: "field", type: "data", label: "Field", read_only: true }}
        value="x"
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Field")).toHaveAttribute("readonly");
    expect(screen.getByLabelText("Field")).toBeEnabled();
  });

  it("rich text is reached and read with its form", async () => {
    render(
      <RichTextWidget
        def={{ name: "field", type: "rich_text", label: "Field" }}
        value="<b>bold</b>"
        onChange={vi.fn()}
        readOnly
      />,
    );
    await userEvent.setup().tab();
    const field = screen.getByRole("textbox", { name: "Field" });
    expect(field).toHaveFocus();
    expect(field).toHaveAttribute("aria-readonly", "true");
    expect(field).toHaveTextContent("bold");
  });

  it.each([
    ["check", "checkbox", CheckWidget, {}],
    ["check", "switch", CheckWidget, { variant: "switch" }],
    ["multi_select", "checkbox", MultiSelectWidget, { choices: ["Red"] }],
  ] as const)(
    "%s as %s: reached, and a click changes nothing",
    async (type, role, Widget, options) => {
      const user = userEvent.setup();
      const onChange = vi.fn();
      const def = { name: "field", type, label: "Field", options } as unknown as FieldDef;
      const value = type === "check" ? true : ["Red"];
      const { rerender } = render(<Widget def={def} value={value} onChange={onChange} readOnly />);
      await user.tab();
      const box = screen.getByRole(role);
      expect(box).toHaveFocus();
      expect(box).toHaveAttribute("aria-readonly", "true");
      await user.click(box);
      await user.keyboard(" ");
      expect(box).toBeChecked();
      expect(onChange).not.toHaveBeenCalled();
      rerender(<Widget def={def} value={value} onChange={onChange} />);
      await user.click(box);
      expect(onChange).toHaveBeenCalledOnce();
    },
  );
});
