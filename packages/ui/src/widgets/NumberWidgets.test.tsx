// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import {
  decimalEditText,
  type FieldDef,
  frontendRegistry,
  SUPPORTED_LANGUAGES,
} from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { usePhoneViewport as phoneViewport } from "../../tests/viewport.js";
import { registerDefaultWidgets } from "./defaults.js";
import { IntWidget } from "./IntWidget.js";
import {
  CurrencyWidget,
  DecimalWidget,
  NumberWidget,
  PercentWidget,
  QuantityWidget,
} from "./NumberWidget.js";
import { TableWidget } from "./TableWidget.js";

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

  it("uses the currency of the document field that currency_field names", () => {
    render(
      <CurrencyWidget
        def={def({ type: "currency", options: { currency_field: "base_currency" } })}
        value="1234"
        onChange={vi.fn()}
        formValues={{ currency_code: "EUR", base_currency: "USD" }}
        locale="en-US"
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveValue("$1,234.00");
  });

  it("cannot be changed when the field is read_only", () => {
    const onChange = vi.fn();
    render(
      <CurrencyWidget
        def={def({ type: "currency", read_only: true, options: { currency: "USD" } })}
        value={1}
        onChange={onChange}
      />,
    );
    expect(screen.getByLabelText("Amount")).toHaveAttribute("readonly");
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

  it("does not make one whole number of two pasted cells", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<IntWidget def={def({ type: "int" })} value={5} onChange={onChange} />);
    await user.click(screen.getByLabelText("Amount"));
    await user.paste("1\t2");
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("status")).toHaveTextContent(/Several cells were copied/);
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

describe.each(SUPPORTED_LANGUAGES.map(({ code }) => code))("numbers in %s", (language) => {
  const rate: FieldDef = { name: "rate", type: "decimal", label: "Rate" };
  const lines: FieldDef = {
    name: "lines",
    type: "table",
    label: "Lines",
    options: { fields: [{ name: "note", type: "data", label: "Note" }, rate] },
  };

  /** The same number in the three places it can be edited. */
  const places: Record<string, () => Promise<{ input: HTMLElement; sent: () => unknown }>> = {
    "the form": () => {
      const onChange = vi.fn();
      function Field() {
        const [value, setValue] = useState<unknown>("19.90");
        onChange.mockImplementation(setValue);
        return <DecimalWidget def={rate} value={value} onChange={onChange} locale={language} />;
      }
      render(<Field />);
      return Promise.resolve({
        input: screen.getByLabelText("Rate"),
        sent: () => onChange.mock.lastCall?.[0] as unknown,
      });
    },
    "the grid": () => Promise.resolve(renderRows("Rate row 1")),
    "the row sheet": async () => {
      registerDefaultWidgets(frontendRegistry);
      phoneViewport();
      const user = userEvent.setup();
      const rows = renderRows(null);
      await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
      return { ...rows, input: await screen.findByRole("textbox", { name: "Rate" }) };
    },
  };

  function renderRows(label: string | null) {
    const onChange = vi.fn();
    function Rows() {
      const [value, setValue] = useState<unknown>([{ note: "x", rate: "19.90" }]);
      onChange.mockImplementation(setValue);
      return <TableWidget def={lines} value={value} onChange={onChange} locale={language} />;
    }
    render(<Rows />);
    return {
      input: label === null ? document.body : screen.getByLabelText(label),
      sent: () => (onChange.mock.lastCall?.[0] as { rate: unknown }[] | undefined)?.[0]?.rate,
    };
  }

  describe.each(Object.keys(places))("in %s", (place) => {
    it("corrects 19.90 to 19.95", async () => {
      const user = userEvent.setup();
      const { input, sent } = await places[place]!();
      await user.click(input);
      // While editing, the number looks the way the language writes it.
      const written = new Intl.NumberFormat(language, { minimumFractionDigits: 2 }).format(19.9);
      expect(input).toHaveValue(written);
      await user.keyboard("{End}{Backspace}5");
      expect(sent()).toBe("19.95");
    });

    it.each(["1.234,56", "1,234.56", "1 234,56"])("reads the pasted %s", async (text) => {
      const user = userEvent.setup();
      const { input, sent } = await places[place]!();
      await user.clear(input);
      await user.click(input);
      await user.paste(text);
      expect(sent()).toBe("1234.56");
      expect(screen.queryByText(/was read as/)).not.toBeInTheDocument();
    });

    it("does not make one number of two pasted cells", async () => {
      const user = userEvent.setup();
      const { input, sent } = await places[place]!();
      await user.click(input);
      const before = (input as HTMLInputElement).value;
      await user.paste("1\t2");
      expect(sent()).toBeUndefined();
      expect(input).toHaveValue(before);
      expect(screen.getByText(/Several cells were copied/)).toBeInTheDocument();

      // One cell comes with a line break at its end.
      await user.clear(input);
      await user.paste("12\r\n");
      expect(sent()).toBe("12");
      expect(screen.queryByText(/Several cells were copied/)).not.toBeInTheDocument();
    });

    it("explains nothing while a number is typed", async () => {
      const user = userEvent.setup();
      const { input } = await places[place]!();
      await user.clear(input);
      await user.type(input, "1.234");
      expect(screen.queryByText(/was read as/)).not.toBeInTheDocument();
    });

    it("says how it read a pasted number with two meanings", async () => {
      const user = userEvent.setup();
      const { input, sent } = await places[place]!();
      await user.clear(input);
      await user.click(input);
      await user.paste("1.234");
      expect(["1234", "1.234"]).toContain(sent());
      const whole = sent() === "1234";
      const notice = screen.getByText(/“1\.234” was read as/);
      const decimal = decimalEditText("1.234", language);
      expect(notice).toHaveTextContent(
        whole ? "the whole number 1234" : `the decimal number ${decimal}, not as thousands`,
      );
      // It stays when the field is left, and goes with the next edit.
      await user.tab();
      expect(notice).toBeInTheDocument();
      await user.click(input);
      await user.keyboard("{End}5");
      expect(screen.queryByText(/was read as/)).not.toBeInTheDocument();
    });
  });
});

describe("integers", () => {
  it.each([
    ["1.234", "de", 1234],
    ["1,234", "de", 1234],
    ["1.234", "en", 1234],
    ["1 234 567", "hu", 1234567],
    ["1.234.567", "en", 1234567],
  ])("reads %s in %s as thousands", async (text, locale, value) => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <IntWidget def={def({ type: "int" })} value={null} onChange={onChange} locale={locale} />,
    );
    await user.click(screen.getByLabelText("Amount"));
    await user.paste(text);
    expect(onChange).toHaveBeenLastCalledWith(value);
  });
});

describe("a number that is not finished yet", () => {
  it.each(["currency", "percent", "quantity", "decimal"] as const)(
    "keeps a %s on the page while its decimal sign is the last thing typed",
    async (kind) => {
      const user = userEvent.setup();
      function Form() {
        const [value, setValue] = useState<unknown>(null);
        const def = { name: "n", type: kind, label: "Number", options: { currency: "USD" } };
        return <NumberWidget def={def} kind={kind} value={value} onChange={setValue} locale="en" />;
      }
      render(<Form />);
      const input = screen.getByRole("textbox", { name: "Number" });
      await user.type(input, "19.");
      expect(input).toHaveValue("19.");
      await user.type(input, "5");
      expect(input).toHaveValue("19.5");
    },
  );
});
