// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { IntWidget } from "./IntWidget.js";
import { CurrencyWidget, DecimalWidget, PercentWidget, QuantityWidget } from "./NumberWidget.js";

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return { name: "amount", type: "decimal", label: "Amount", ...overrides };
}

describe("IntWidget", () => {
  it("groups digits when blurred and edits raw when focused", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <IntWidget def={def({ type: "int" })} value={1234567} onChange={onChange} locale="en-US" />,
    );
    const input = screen.getByLabelText("Amount");
    expect(input).toHaveValue("1,234,567");
    await user.click(input);
    expect(input).toHaveValue("1234567");
    await user.clear(input);
    await user.type(input, "9876");
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith(9876);
  });

  it("disables and announces errors", () => {
    const onChange = vi.fn();
    render(
      <IntWidget
        def={def({ type: "int" })}
        value={1}
        onChange={onChange}
        error="Too big"
        disabled
      />,
    );
    expect(screen.getByLabelText("Amount")).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Too big");
  });
});

describe("DecimalWidget", () => {
  it("formats with precision and writes back the exact decimal string", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <DecimalWidget
        def={def({ options: { precision: 2 } })}
        value={1234.5}
        onChange={onChange}
        locale="en-US"
      />,
    );
    const input = screen.getByLabelText("Amount");
    expect(input).toHaveValue("1,234.50");
    await user.click(input);
    await user.clear(input);
    await user.type(input, "99.25");
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith("99.25");
  });

  it("accepts the API string form and clears to null", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <DecimalWidget
        def={def({ options: { precision: 2 } })}
        value="39.98"
        onChange={onChange}
        locale="en-US"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("39.98");
    await user.click(screen.getByLabelText("Amount"));
    await user.clear(screen.getByLabelText("Amount"));
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("keeps large decimals exact without float64", () => {
    const onChange = vi.fn();
    render(
      <DecimalWidget
        def={def()}
        value="12345678901234567890.12"
        onChange={onChange}
        locale="en-US"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("12,345,678,901,234,567,890.12");
  });

  it("parses locale grouping back to an exact string", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<DecimalWidget def={def()} value="1234.5" onChange={onChange} locale="de-DE" />);
    expect(screen.getByLabelText("Amount")).toHaveValue("1.234,5");
    const input = screen.getByLabelText("Amount");
    await user.click(input);
    await user.clear(input);
    await user.type(input, "1.234,50");
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith("1234.50");
  });
});

describe("CurrencyWidget", () => {
  it("uses the ISO code from options.currency", () => {
    const onChange = vi.fn();
    render(
      <CurrencyWidget
        def={def({ type: "currency", options: { currency: "USD" } })}
        value="1234"
        onChange={onChange}
        locale="en-US"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("$1,234.00");
  });

  it("disables when the field is read_only", () => {
    const onChange = vi.fn();
    render(
      <CurrencyWidget
        def={def({ type: "currency", read_only: true, options: { currency: "USD" } })}
        value={1}
        onChange={onChange}
      />,
    );
    expect(screen.getByLabelText("Amount")).toBeDisabled();
  });
});

describe("PercentWidget", () => {
  it("appends a suffix without scaling the stored value", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <PercentWidget
        def={def({ type: "percent" })}
        value="19"
        onChange={onChange}
        locale="en-US"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("19%");
    const input = screen.getByLabelText("Amount");
    await user.click(input);
    await user.clear(input);
    await user.type(input, "7.5");
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith("7.5");
  });
});

describe("QuantityWidget", () => {
  it("formats quantities and surfaces errors", () => {
    const onChange = vi.fn();
    render(
      <QuantityWidget
        def={def({ type: "quantity" })}
        value="1500"
        onChange={onChange}
        locale="en-US"
        error="No stock"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("1,500");
    expect(screen.getByRole("alert")).toHaveTextContent("No stock");
  });
});

describe("locale-aware money and percent display", () => {
  it("never hides stored fillér but shows whole forint without them", () => {
    const { rerender } = render(
      <CurrencyWidget
        def={def({ type: "currency", options: { currency: "HUF" } })}
        value="301.50"
        onChange={() => undefined}
        locale="hu"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("301,50\u00a0Ft");
    rerender(
      <CurrencyWidget
        def={def({ type: "currency", options: { currency: "HUF" } })}
        value="302"
        onChange={() => undefined}
        locale="hu"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("302\u00a0Ft");
  });

  it("keeps two places for a two-place currency", () => {
    render(
      <CurrencyWidget
        def={def({ type: "currency", options: { currency: "EUR" } })}
        value="1234.5"
        onChange={() => undefined}
        locale="hu"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("1\u00a0234,50\u00a0EUR");
  });

  it("formats percent values with the locale suffix, not a hard-coded space", () => {
    render(
      <PercentWidget
        def={def({ type: "percent" })}
        value="19"
        onChange={() => undefined}
        locale="de"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("19\u00a0%");
  });
});

describe("typing into a number field", () => {
  const amount = def();

  it("writes every keystroke and keeps the text as typed", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    function Field() {
      const [value, setValue] = useState<unknown>(null);
      return (
        <DecimalWidget
          def={amount}
          value={value}
          locale="en-US"
          onChange={(next) => {
            setValue(next);
            onChange(next);
          }}
        />
      );
    }
    render(<Field />);

    await user.type(screen.getByLabelText("Amount"), "1.50");

    expect(screen.getByLabelText("Amount")).toHaveValue("1.50");
    expect(onChange.mock.calls.map(([value]) => value as unknown)).toEqual([
      "1",
      "1.",
      "1.5",
      "1.50",
    ]);
  });

  it("does not write anything when the field is only visited", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<IntWidget def={def({ type: "int" })} value={5} onChange={onChange} />);
    await user.click(screen.getByLabelText("Amount"));
    await user.tab();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("follows a value that changes from outside while the field has the focus", async () => {
    const user = userEvent.setup();
    const field = (value: string) => (
      <DecimalWidget def={amount} value={value} onChange={vi.fn()} locale="en-US" />
    );
    const { rerender } = render(field("4"));
    await user.type(screen.getByLabelText("Amount"), "2");
    expect(screen.getByLabelText("Amount")).toHaveValue("42");

    rerender(field("7"));
    expect(screen.getByLabelText("Amount")).toHaveValue("7");
  });
});
