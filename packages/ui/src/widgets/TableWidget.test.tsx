// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef } from "@justerp/engine";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { TableWidget } from "./TableWidget.js";

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return {
    name: "items",
    type: "table",
    label: "Items",
    options: {
      fields: [
        { name: "item", type: "data", label: "Item" },
        { name: "qty", type: "int", label: "Qty" },
        { name: "done", type: "check", label: "Done" },
      ],
    },
    ...overrides,
  };
}

const rows = [{ item: "Bolt", qty: 4, done: false }];

describe("TableWidget", () => {
  it("renders one editor per cell and writes back cell edits", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<TableWidget def={def()} value={rows} onChange={onChange} />);
    expect(screen.getByRole("grid", { name: "Items" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Item row 1"), { target: { value: "Nut" } });
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Nut", qty: 4, done: false }]);
    await user.click(screen.getByLabelText("Done row 1"));
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Bolt", qty: 4, done: true }]);
  });

  it("renders read-only text when locked and explains missing columns", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <TableWidget def={def()} value={rows} onChange={onChange} readOnly />,
    );
    expect(screen.getByText("Bolt")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add row" })).not.toBeInTheDocument();
    rerender(
      <TableWidget
        def={{ name: "items", type: "table", label: "Items" }}
        value={[]}
        onChange={onChange}
      />,
    );
    expect(screen.getByText("No columns defined for this table.")).toBeInTheDocument();
  });

  it("edits a select cell by its label and saves the value", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    const status = {
      name: "status",
      type: "select",
      label: "Status",
      options: {
        choices: [
          { value: "Active", label: "Élő" },
          { value: "Closed", label: "Lezárt" },
        ],
      },
    };
    render(
      <TableWidget
        def={def({ options: { fields: [status] } })}
        value={[{ status: "Active" }]}
        onChange={onChange}
      />,
    );
    const cell = screen.getByRole("combobox", { name: "Status row 1" });
    expect(cell).toHaveTextContent("Élő");
    await user.click(cell);
    await user.click(await screen.findByRole("option", { name: "Lezárt" }));
    expect(onChange).toHaveBeenLastCalledWith([{ status: "Closed" }]);
  });

  it("reads a locked select cell by its label", () => {
    const status = {
      name: "status",
      type: "select",
      label: "Status",
      options: { choices: [{ value: "Active", label: "Élő" }] },
    };
    render(
      <TableWidget
        def={def({ options: { fields: [status] } })}
        value={[{ status: "Active" }]}
        onChange={vi.fn()}
        readOnly
      />,
    );
    expect(screen.getByText("Élő")).toBeInTheDocument();
    expect(screen.queryByText("Active")).not.toBeInTheDocument();
  });

  it("shows read-only columns as text beside editable ones", () => {
    const columns: FieldDef[] = [
      { name: "qty", type: "quantity", label: "Qty" },
      { name: "amount", type: "currency", label: "Amount", read_only: true },
    ];
    render(
      <TableWidget
        def={def({ options: { fields: columns } })}
        value={[{ qty: "2", amount: "108.00" }]}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Qty row 1")).toBeEnabled();
    expect(screen.queryByLabelText("Amount row 1")).not.toBeInTheDocument();
    expect(screen.getByText(/108/)).toBeInTheDocument();
  });

  it("shows amounts in the currency their column and total name", () => {
    const inBase = { read_only: true, options: { currency_field: "base_currency" } };
    const ofParent = (field: string) => ({
      read_only: true,
      options: { currency_field: `parent.${field}` },
    });
    render(
      <TableWidget
        def={def({
          options: {
            fields: [
              { name: "tax", type: "currency", label: "Tax", ...ofParent("currency_code") },
              {
                name: "base_tax",
                type: "currency",
                label: "Base tax",
                ...ofParent("base_currency"),
              },
              {
                name: "settled",
                type: "currency",
                label: "Settled",
                read_only: true,
                options: { company_currency: true },
              },
            ],
          },
        })}
        value={[{ tax: "10", base_tax: "12", settled: "11" }]}
        onChange={vi.fn()}
        totals={[{ name: "base_total", type: "currency", label: "Base total", ...inBase }]}
        formValues={{ currency_code: "EUR", base_currency: "USD", base_total: "13" }}
        locale="en-US"
      />,
    );
    expect(screen.getByText("€10.00")).toBeInTheDocument();
    expect(screen.getByText("$12.00")).toBeInTheDocument();
    expect(screen.getByText("$11.00")).toBeInTheDocument();
    expect(screen.getByText("$13.00")).toBeInTheDocument();
  });

  it("announces errors", () => {
    const onChange = vi.fn();
    render(<TableWidget def={def()} value={[]} onChange={onChange} error="Need one row" />);
    expect(screen.getByRole("alert")).toHaveTextContent("Need one row");
  });

  it("shows a cell's validation message, and keeps the focus when typing clears it", async () => {
    const user = userEvent.setup();
    const table = (rowErrors: (Record<string, string> | undefined)[]) => (
      <TableWidget def={def()} value={rows} onChange={vi.fn()} rowErrors={rowErrors} />
    );
    const { rerender } = render(table([{ item: "Item is required" }]));

    const cell = screen.getByLabelText("Item row 1");
    expect(cell).toHaveAttribute("aria-invalid", "true");
    expect(cell).toHaveAccessibleDescription("Row 1: Item is required");
    await user.click(cell);
    rerender(table([]));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Item row 1")).toHaveFocus();
  });

  it("keeps decimal cells as exact strings", async () => {
    const decimalDef = def({
      options: {
        fields: [
          { name: "item", type: "data", label: "Item" },
          { name: "qty", type: "quantity", label: "Qty" },
          { name: "rate", type: "decimal", label: "Rate" },
        ],
      },
    });
    const onChange = vi.fn();
    render(
      <TableWidget
        def={decimalDef}
        value={[{ item: "Bolt", qty: "2", rate: "19.99" }]}
        onChange={onChange}
      />,
    );
    expect(screen.getByLabelText("Qty row 1")).toHaveValue("2");
    expect(screen.getByLabelText("Rate row 1")).toHaveValue("19.99");
    fireEvent.change(screen.getByLabelText("Rate row 1"), { target: { value: "20.50" } });
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Bolt", qty: "2", rate: "20.50" }]);
    fireEvent.change(screen.getByLabelText("Qty row 1"), { target: { value: "" } });
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Bolt", qty: null, rate: "19.99" }]);
  });
});

describe("TableWidget locale", () => {
  const decimalDef: FieldDef = {
    name: "items",
    type: "table",
    label: "Items",
    options: {
      fields: [
        { name: "item", type: "data", label: "Item" },
        { name: "rate", type: "decimal", label: "Rate" },
      ],
    },
  };

  function renderLocale(locale: string) {
    const onChange = vi.fn();
    render(
      <TableWidget
        def={decimalDef}
        value={[{ item: "Bolt", rate: "19.99" }]}
        onChange={onChange}
        locale={locale}
      />,
    );
    return onChange;
  }

  it("displays and parses decimal cells in hu even with an en browser", () => {
    const onChange = renderLocale("hu");
    const input = screen.getByLabelText("Rate row 1");
    expect(input).toHaveValue("19,99");
    fireEvent.change(input, { target: { value: "1234,56" } });
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Bolt", rate: "1234.56" }]);
    fireEvent.change(input, { target: { value: "1 234,56" } });
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Bolt", rate: "1234.56" }]);
    fireEvent.change(input, { target: { value: "1.234,56" } });
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Bolt", rate: "1234.56" }]);
  });

  it("uses en-US separators in the reverse locale combination", () => {
    const onChange = renderLocale("en-US");
    const input = screen.getByLabelText("Rate row 1");
    expect(input).toHaveValue("19.99");
    fireEvent.change(input, { target: { value: "1,234.56" } });
    expect(onChange).toHaveBeenLastCalledWith([{ item: "Bolt", rate: "1234.56" }]);
  });
});
