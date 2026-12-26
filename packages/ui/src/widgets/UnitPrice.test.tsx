// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { type FieldDef, frontendRegistry } from "@justerp/engine";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { registerDefaultWidgets } from "./defaults.js";
import { formatFieldValue } from "./field-display.js";
import { TableWidget } from "./TableWidget.js";

const RATE: FieldDef = {
  name: "rate",
  type: "currency",
  label: "Rate",
  options: { unit_price: true },
};
const LINES: FieldDef = {
  name: "lines",
  type: "table",
  label: "Lines",
  options: {
    fields: [
      { name: "text", type: "data", label: "Text" },
      RATE,
      { name: "amount", type: "currency", label: "Amount", read_only: true },
    ],
  },
};

function open(readOnly: boolean): void {
  render(
    <TableWidget
      def={LINES}
      value={[{ id: "l1", text: "Screw", rate: "0.0035", amount: "35.00" }]}
      onChange={() => undefined}
      formValues={{ currency_code: "USD" }}
      readOnly={readOnly}
      locale="en"
    />,
  );
}

function onPhone(): void {
  vi.stubGlobal("matchMedia", () => ({
    matches: true,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
  onTestFinished(() => {
    vi.unstubAllGlobals();
  });
}

beforeEach(() => {
  registerDefaultWidgets(frontendRegistry);
});

describe("a price per unit", () => {
  it.each([
    ["0.0035", "USD", "en", "$0.0035"],
    ["19.9", "USD", "en", "$19.90"],
    ["1250.000000", "USD", "en", "$1,250.00"],
    ["-0.125", "USD", "en", "-$0.125"],
    ["0.0035", "HUF", "hu", "0,0035\u00a0Ft"],
    ["1200.0000", "HUF", "hu", "1\u00a0200\u00a0Ft"],
    ["1.5", "HUF", "hu", "1,50\u00a0Ft"],
  ])("%s %s in %s reads %s", (value, currency, locale, text) => {
    expect(formatFieldValue(RATE, value, { currency, locale, yes: "", no: "" })).toBe(text);
  });

  it("is not how an amount is shown", () => {
    const amount: FieldDef = { name: "amount", type: "currency" };
    const options = { currency: "USD", locale: "en", yes: "", no: "" };
    expect(formatFieldValue(amount, "35.0049", options)).toBe("$35.00");
  });

  it("shows in the grid and in the opened row", async () => {
    open(false);
    expect(screen.getByLabelText("Rate row 1")).toHaveValue("$0.0035");
    await userEvent.setup().click(screen.getByLabelText("Rate row 1"));
    expect(screen.getByLabelText("Rate row 1")).toHaveValue("0.0035");
    await userEvent.keyboard("{Alt>}{Enter}{/Alt}");
    const sheet = await screen.findByRole("dialog");
    expect(within(sheet).getByLabelText("Rate")).toHaveValue("$0.0035");
  });

  it("shows in a document that is only read", () => {
    open(true);
    expect(screen.getByRole("cell", { name: "$0.0035" })).toBeInTheDocument();
  });

  it("shows on a phone", () => {
    onPhone();
    open(false);
    expect(screen.getByRole("button", { name: /Edit row 1/ })).toHaveTextContent("Rate $0.0035");
  });
});
