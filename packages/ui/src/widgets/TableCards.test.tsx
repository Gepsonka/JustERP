// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { type FieldDef, frontendRegistry, type WidgetProps } from "@justerp/engine";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type JSX, useState } from "react";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { rotateToLandscape, usePhoneViewport } from "../../tests/viewport.js";
import { registerDefaultWidgets } from "./defaults.js";
import { HideFieldLabels } from "./field.js";
import { clearLinkLabelCache } from "./link-labels.js";
import { TableWidget, type TableWidgetExtra } from "./TableWidget.js";

type Row = Record<string, unknown>;

/** Columns arrive alphabetically from the compiler, as here. */
const LINES: FieldDef = {
  name: "lines",
  type: "table",
  label: "Lines",
  target: "test.OrderLine",
  options: {
    fields: [
      { name: "amount", type: "currency", label: "Amount" },
      { name: "discount", type: "percent", label: "Discount" },
      { name: "item", type: "link", label: "Item", required: true, target: "test.Item" },
      { name: "qty", type: "quantity", label: "Quantity", required: true },
    ],
  },
};

const BOLT: Row = { id: "row-a", item: "item-bolt", qty: "4", amount: "19.90", discount: "0" };
const NUT: Row = { id: "row-b", item: "item-nut", qty: "10", amount: "5.00", discount: "10" };
const TITLES: Record<string, string> = { "item-bolt": "Bolt M8", "item-nut": "Nut M8" };

interface HarnessProps extends TableWidgetExtra {
  def?: FieldDef;
  initial: Row[];
  onRows?: (rows: Row[]) => void;
  readOnly?: boolean;
}

/** Holds the value like the form does. */
function Harness({ initial, onRows, readOnly = false, ...extra }: HarnessProps): JSX.Element {
  const [rows, setRows] = useState(initial);
  return (
    <HideFieldLabels>
      <TableWidget
        def={LINES}
        value={rows}
        readOnly={readOnly}
        locale="en"
        formValues={{ currency_code: "USD", grand_total: "24.90" }}
        columnExtras={() => ({ loadLabel: (id) => Promise.resolve(TITLES[id] ?? null) })}
        onChange={(next) => {
          setRows(next as Row[]);
          onRows?.(next as Row[]);
        }}
        {...extra}
      />
    </HideFieldLabels>
  );
}

function cards(): HTMLElement[] {
  return screen.getAllByRole("listitem");
}

beforeEach(() => {
  usePhoneViewport();
  clearLinkLabelCache();
  registerDefaultWidgets(frontendRegistry);
});

describe("TableWidget on a phone", () => {
  it("shows a card per row: linked title, filled-in values, no optional zeros", async () => {
    render(<Harness initial={[BOLT, NUT]} />);

    expect(await screen.findByText("Bolt M8")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(cards()[0]).toHaveTextContent("Quantity 4");
    expect(cards()[0]).toHaveTextContent("Amount $19.90");
    expect(cards()[0]).not.toHaveTextContent("Discount");
    expect(cards()[1]).toHaveTextContent("Discount 10%");
  });

  it("describes a row by the columns the view chose", async () => {
    const viewColumns = ["qty", "amount"].map((field) => ({ column: { id: `c_${field}`, field } }));
    const user = userEvent.setup();
    render(<Harness initial={[NUT]} viewColumns={viewColumns} />);

    expect(cards()[0]).toHaveTextContent("Amount $5.00");
    expect(cards()[0]).not.toHaveTextContent("Discount");
    // The sheet still has every column.
    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    expect(await screen.findByRole("textbox", { name: /Discount/ })).toHaveValue("10%");
  });

  it("edits a row in a sheet with labelled fields, the row's title first", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT, NUT]} onRows={onRows} />);

    await user.click(screen.getByRole("button", { name: /Edit row 2/ }));
    const sheet = await screen.findByRole("dialog", { name: "Lines: row 2 of 2" });
    expect(within(sheet).getByText("Quantity")).not.toHaveClass("sr-only");
    const [first] = within(sheet).getAllByRole("combobox");
    expect(first).toHaveAccessibleName(/Item/);
    const quantity = within(sheet).getByRole("textbox", { name: /Quantity/ });
    expect(quantity).toHaveAttribute("inputmode", "decimal");
    await user.clear(quantity);
    await user.type(quantity, "12.50");
    await user.click(within(sheet).getByRole("button", { name: "Done" }));

    expect(onRows).toHaveBeenLastCalledWith([BOLT, { ...NUT, qty: "12.50" }]);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: /Edit row 2/ })).toHaveFocus();
  });

  it("keeps a number that is still being typed when Escape closes the sheet", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} onRows={onRows} />);

    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    const quantity = await screen.findByRole("textbox", { name: /Quantity/ });
    await user.clear(quantity);
    await user.type(quantity, "7");
    await user.keyboard("{Escape}");

    expect(onRows).toHaveBeenLastCalledWith([{ ...BOLT, qty: "7" }]);
  });

  it("adds a row and opens it, and drops it again when nothing was entered", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} onRows={onRows} />);

    await user.click(screen.getByRole("button", { name: "Add row" }));
    expect(await screen.findByRole("dialog", { name: "Lines: row 2 of 2" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onRows).toHaveBeenLastCalledWith([BOLT]);

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Add row" }));
    await user.type(await screen.findByRole("textbox", { name: /Quantity/ }), "3");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onRows).toHaveBeenLastCalledWith([BOLT, { qty: "3" }]);
  });

  it("shows the defaults in a new row, which alone make no row", async () => {
    const columns = LINES.options?.fields ?? [];
    const def: FieldDef = {
      ...LINES,
      options: {
        fields: columns.map((column) =>
          column.name === "discount" ? { ...column, default: "5" } : column,
        ),
      },
    };
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} onRows={onRows} def={def} />);

    await user.click(screen.getByRole("button", { name: "Add row" }));
    expect(await screen.findByRole("textbox", { name: /Discount/ })).toHaveValue("5%");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onRows).toHaveBeenLastCalledWith([BOLT]);

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Add row" }));
    await user.type(await screen.findByRole("textbox", { name: /Quantity/ }), "3");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onRows).toHaveBeenLastCalledWith([BOLT, { qty: "3", discount: "5" }]);
  });

  it("ticks the box of a new row in the sheet when it starts ticked", async () => {
    const def: FieldDef = {
      ...LINES,
      options: {
        fields: [
          ...(LINES.options?.fields ?? []),
          { name: "fragile", type: "check", label: "Fragile", default: true },
        ],
      },
    };
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} onRows={onRows} def={def} />);

    await user.click(screen.getByRole("button", { name: "Add row" }));
    expect(await screen.findByRole("checkbox", { name: /Fragile/ })).toBeChecked();
    // Unticked on purpose, it stays unticked and the row counts.
    await user.click(screen.getByRole("checkbox", { name: /Fragile/ }));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onRows).toHaveBeenLastCalledWith([BOLT, { fragile: false }]);
  });

  it("moves rows without losing their identity and announces it", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT, NUT]} onRows={onRows} />);

    await user.click(screen.getByRole("button", { name: "Actions for row 1" }));
    expect(await screen.findByRole("menuitem", { name: "Move up" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.click(screen.getByRole("menuitem", { name: "Move down" }));

    expect(onRows).toHaveBeenLastCalledWith([NUT, BOLT]);
    expect(screen.getByRole("status")).toHaveTextContent("Row 1 moved to position 2.");
    await waitFor(() => expect(cards()[1]).toHaveTextContent("Bolt M8"));
    // The focus stays with the row that moved.
    expect(screen.getByRole("button", { name: "Actions for row 2" })).toHaveFocus();
  });

  it("removes a row and leaves the focus on Add row", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT, NUT]} onRows={onRows} />);

    await user.click(screen.getByRole("button", { name: "Actions for row 1" }));
    await user.click(await screen.findByRole("menuitem", { name: "Remove" }));

    expect(onRows).toHaveBeenLastCalledWith([NUT]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Add row" })).toHaveFocus());
  });

  it("lets a locked document be read in full but not changed", async () => {
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} readOnly />);

    expect(screen.queryByRole("button", { name: "Add row" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Actions for row/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /View row 1/ }));
    const sheet = await screen.findByRole("dialog");
    expect(within(sheet).getByRole("textbox", { name: /Discount/ })).toHaveAttribute("readonly");
    expect(within(sheet).queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
  });

  it("keeps the document's totals below the rows and says when they are out of date", () => {
    const totals: FieldDef[] = [{ name: "grand_total", type: "currency", label: "Grand total" }];
    const { rerender } = render(<Harness initial={[BOLT]} totals={totals} />);

    const region = screen.getByRole("region", { name: "Totals" });
    expect(region).toHaveTextContent("Grand total$24.90");
    expect(region).not.toHaveTextContent("Totals update when you save.");

    rerender(<Harness initial={[BOLT]} totals={totals} totalsStale />);
    expect(region).toHaveTextContent("Totals update when you save.");
  });

  it("writes every keystroke, so the form knows about the edit at once", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} onRows={onRows} />);

    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    await user.type(await screen.findByRole("textbox", { name: /Quantity/ }), "5");

    expect(onRows).toHaveBeenLastCalledWith([{ ...BOLT, qty: "45" }]);
  });

  it("keeps the open row when the server removes a row above it", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    const table = (rows: Row[]): JSX.Element => (
      <TableWidget def={LINES} value={rows} onChange={onRows} locale="en" />
    );
    const { rerender } = render(table([BOLT, NUT]));
    await user.click(screen.getByRole("button", { name: /Edit row 2/ }));
    await screen.findByRole("dialog", { name: "Lines: row 2 of 2" });

    rerender(table([NUT]));

    const sheet = screen.getByRole("dialog", { name: "Lines: row 1 of 1" });
    const quantity = within(sheet).getByRole("textbox", { name: /Quantity/ });
    expect(quantity).toHaveValue("10");
    await user.type(quantity, "0");
    expect(onRows).toHaveBeenLastCalledWith([{ ...NUT, qty: "100" }]);
  });

  it("closes the row instead of showing another one when the open row is gone", async () => {
    const user = userEvent.setup();
    const table = (rows: Row[]): JSX.Element => (
      <TableWidget def={LINES} value={rows} onChange={vi.fn()} locale="en" />
    );
    const { rerender } = render(table([BOLT, NUT]));
    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    await screen.findByRole("dialog");

    rerender(table([NUT]));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("removes the open row from the sheet", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT, NUT]} onRows={onRows} />);

    await user.click(screen.getByRole("button", { name: /Edit row 2/ }));
    const sheet = await screen.findByRole("dialog");
    await user.click(within(sheet).getByRole("button", { name: "Remove" }));

    expect(onRows).toHaveBeenLastCalledWith([BOLT]);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Add row" })).toHaveFocus();
  });

  it("shows read-only columns as text", async () => {
    const user = userEvent.setup();
    const [amount, ...others] = LINES.options?.fields ?? [];
    const def: FieldDef = {
      ...LINES,
      options: { fields: [{ ...amount, read_only: true } as FieldDef, ...others] },
    };
    render(
      <TableWidget
        def={def}
        value={[BOLT]}
        onChange={vi.fn()}
        locale="en"
        formValues={{ currency_code: "USD" }}
      />,
    );

    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    expect(await screen.findByRole("textbox", { name: /Quantity/ })).not.toHaveAttribute(
      "readonly",
    );
    expect(screen.queryByRole("textbox", { name: /Amount/ })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Amount")).toHaveTextContent("$19.90");
  });

  it("writes null when a cell is emptied, whatever its type", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    const def: FieldDef = {
      ...LINES,
      options: {
        fields: [
          { name: "note", type: "data", label: "Note" },
          { name: "remarks", type: "text", label: "Remarks" },
          { name: "discount", type: "percent", label: "Discount" },
        ],
      },
    };
    const row = { id: "row-a", note: "x", remarks: "y", discount: "5" };
    render(<TableWidget def={def} value={[row]} onChange={onRows} locale="en" />);

    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    for (const name of ["note", "remarks", "discount"] as const) {
      await user.clear(await screen.findByRole("textbox", { name: new RegExp(name, "i") }));
      expect(onRows).toHaveBeenLastCalledWith([{ ...row, [name]: null }]);
    }
  });

  describe("with a widget that writes on blur", () => {
    /** A third-party widget may work this way: two writes before the next render. */
    function LateWidget({ def, onChange, formValues, readOnly }: WidgetProps): JSX.Element {
      return (
        <input
          aria-label={def.name}
          readOnly={readOnly}
          data-currency={formValues?.currency_code}
          onBlur={(event) => {
            onChange(event.target.value);
          }}
        />
      );
    }

    beforeAll(() => {
      frontendRegistry.registerModule({
        name: "late",
        widgets: { "test.OrderLine.qty": LateWidget, "test.OrderLine.discount": LateWidget },
      });
    });

    afterAll(() => {
      frontendRegistry.setEnabledModules([]);
    });

    it("keeps a new row whose only value arrives while the sheet closes", async () => {
      const onRows = vi.fn();
      const user = userEvent.setup();
      render(<Harness initial={[BOLT]} onRows={onRows} />);

      await user.click(screen.getByRole("button", { name: "Add row" }));
      const quantity = await screen.findByRole("textbox", { name: "qty" });
      expect(quantity).toHaveAttribute("data-currency", "USD");
      await user.type(quantity, "3");
      await user.keyboard("{Escape}");

      expect(onRows).toHaveBeenLastCalledWith([BOLT, { qty: "3" }]);
    });

    it("tells the widget that its column is read-only", async () => {
      const user = userEvent.setup();
      const def: FieldDef = {
        ...LINES,
        options: { fields: [{ name: "qty", type: "quantity", read_only: true }] },
      };
      render(<TableWidget def={def} value={[BOLT]} onChange={vi.fn()} />);
      await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
      expect(await screen.findByRole("textbox", { name: "qty" })).toHaveAttribute("readonly");
    });

    it("keeps both values when two are written before the next render", async () => {
      const onRows = vi.fn();
      const user = userEvent.setup();
      render(<Harness initial={[BOLT]} onRows={onRows} />);
      await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
      const quantity = await screen.findByRole("textbox", { name: "qty" });
      const discount = screen.getByRole("textbox", { name: "discount" });

      act(() => {
        fireEvent.blur(quantity, { target: { value: "8" } });
        fireEvent.blur(discount, { target: { value: "2" } });
      });

      expect(onRows).toHaveBeenLastCalledWith([{ ...BOLT, qty: "8", discount: "2" }]);
    });
  });

  it("opens a row without calling up the keyboard, unless a field needs correcting", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<Harness initial={[BOLT]} />);
    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    expect(await screen.findByRole("dialog")).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Done" }));

    rerender(<Harness initial={[BOLT]} rowErrors={[{ qty: "Quantity is required" }]} />);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const card = screen.getByRole("button", { name: /Edit row 1/ });
    expect(card).toHaveTextContent("Quantity is required");
    await user.click(card);
    const quantity = await screen.findByRole("textbox", { name: /Quantity/ });
    expect(quantity).toHaveFocus();
    expect(quantity).toHaveAccessibleDescription("Quantity is required");
  });

  it("keeps the open row, and what is typed, when the phone is turned", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} onRows={onRows} />);
    await user.click(screen.getByRole("button", { name: "Add row" }));
    await user.type(await screen.findByRole("textbox", { name: /Quantity/ }), "88");

    rotateToLandscape();

    expect(screen.getByRole("textbox", { name: /Quantity/ })).toHaveValue("88");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onRows).toHaveBeenLastCalledWith([BOLT, { qty: "88" }]);
    // Closed, the table follows the width again.
    expect(await screen.findByRole("grid", { name: "Lines" })).toBeInTheDocument();
  });

  it("leaves no empty row behind when the phone is turned right after Add row", async () => {
    const onRows = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial={[BOLT]} onRows={onRows} />);
    await user.click(screen.getByRole("button", { name: "Add row" }));
    await screen.findByRole("dialog");

    rotateToLandscape();
    await user.keyboard("{Escape}");

    expect(onRows).toHaveBeenLastCalledWith([BOLT]);
  });
});
