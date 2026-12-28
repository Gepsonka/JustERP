// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { type FieldDef, frontendRegistry, type LayoutNode } from "@justerp/engine";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { type ComponentProps, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { registerDefaultWidgets } from "./defaults.js";
import { clearLinkLabelCache } from "./link-labels.js";
import type { LinkOption } from "./LinkWidget.js";
import { TableWidget } from "./TableWidget.js";

const ITEMS: LinkOption[] = [
  { id: "i-desk", label: "Oak desk", name: "ITEM-1" },
  { id: "i-chair", label: "Office chair", name: "ITEM-2" },
  { id: "i-lamp", label: "Desk lamp", name: "ITEM-3" },
];

const COLUMNS: FieldDef[] = [
  { name: "item", type: "link", label: "Item", required: true, options: { target: "x.Item" } },
  { name: "qty", type: "decimal", label: "Quantity", required: true },
  { name: "rate", type: "decimal", label: "Rate" },
  { name: "amount", type: "decimal", label: "Amount", read_only: true },
  { name: "remark", type: "text", label: "Remark" },
];

const LINES: FieldDef = {
  name: "lines",
  type: "table",
  label: "Lines",
  options: { fields: COLUMNS },
};

const WITH_DEFAULTS: FieldDef = {
  ...LINES,
  options: {
    fields: COLUMNS.map((column) => ({
      ...column,
      ...(column.name === "qty" && { default: 1 }),
      ...(column.name === "rate" && { default: 9, server_default: true }),
      ...(column.name === "amount" && { default: 0 }),
    })),
  },
};

const VIEW: LayoutNode[] = ["item", "qty", "rate", "amount"].map((field) => ({
  column: { id: `c_${field}`, field },
}));

const DESK = { id: "l1", item: "i-desk", qty: "2", rate: "100", amount: "200" };
const CHAIR = { id: "l2", item: "i-chair", qty: "4", rate: "50", amount: "200" };

const extras = {
  onSearch: (query: string) =>
    Promise.resolve(ITEMS.filter(({ label }) => label.toLowerCase().includes(query.toLowerCase()))),
  loadLabel: (id: string) => Promise.resolve(ITEMS.find((item) => item.id === id)?.label ?? null),
  searchDelay: 0,
};
const columnExtras = (column: FieldDef): object => (column.type === "link" ? extras : {});

type Row = Record<string, unknown>;
type TableWidgetProps = ComponentProps<typeof TableWidget>;

function Harness({
  initial,
  onRows,
  ...props
}: { initial: Row[]; onRows: (rows: Row[]) => void } & Partial<TableWidgetProps>) {
  const [rows, setRows] = useState(initial);
  return (
    <TableWidget
      def={LINES}
      value={rows}
      onChange={(next) => {
        setRows(next as Row[]);
        onRows(next as Row[]);
      }}
      viewColumns={VIEW}
      columnExtras={columnExtras}
      {...props}
    />
  );
}

function setup(initial: Row[], props: Partial<TableWidgetProps> = {}) {
  const onRows = vi.fn<(rows: Row[]) => void>();
  const user = userEvent.setup();
  render(<Harness initial={initial} onRows={onRows} {...props} />);
  return { user, onRows, rows: () => onRows.mock.lastCall?.[0] };
}

const cell = (column: string, row: number): HTMLElement =>
  screen.getByLabelText(`${column} row ${row}`);

async function pickItem(user: UserEvent, row: number, text: string): Promise<void> {
  expect(cell("Item", row)).toHaveFocus();
  await user.keyboard(text);
  await screen.findByRole("option");
}

beforeEach(() => {
  clearLinkLabelCache();
});

describe("entering rows with the keyboard", () => {
  it("fills two rows, items by name, without touching the mouse", async () => {
    const { user, rows } = setup([]);
    await user.tab();

    await pickItem(user, 1, "chair");
    await user.keyboard("{Tab}");
    expect(cell("Quantity", 1)).toHaveFocus();
    await user.keyboard("4{Tab}50{Enter}");
    await waitFor(() => expect(cell("Item", 2)).toHaveFocus());
    await pickItem(user, 2, "lamp");
    await user.keyboard("{Tab}1{Tab}20");

    expect(rows()).toEqual([
      { item: "i-chair", qty: "4", rate: "50" },
      { item: "i-lamp", qty: "1", rate: "20" },
    ]);
    expect(cell("Item", 1)).toHaveTextContent("Office chair");

    // One Enter too many: Escape takes the empty row away again.
    await user.keyboard("{Enter}");
    await waitFor(() => expect(cell("Item", 3)).toHaveFocus());
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText("Item row 3")).not.toBeInTheDocument();
    expect(cell("Item", 2)).toHaveFocus();
    expect(rows()).toHaveLength(2);
  });

  it("offers a row to type into, which is no part of the document until something is in it", async () => {
    const { user, onRows, rows } = setup([]);
    expect(cell("Quantity", 1)).toBeInTheDocument();
    expect(onRows).not.toHaveBeenCalled();
    await user.type(cell("Quantity", 1), "3");
    expect(rows()).toEqual([{ qty: "3" }]);
    await user.clear(cell("Quantity", 1));
    expect(rows()).toEqual([]);
    expect(cell("Quantity", 1)).toHaveFocus();
  });

  it("shows in a new row what the server would fill in, and saves it with what is typed", async () => {
    const { user, onRows, rows } = setup([], { def: WITH_DEFAULTS, viewColumns: [] });
    expect(cell("Quantity", 1)).toHaveValue("1");
    // The server knows better: it is not a suggestion.
    expect(cell("Rate", 1)).toHaveValue("");
    await user.type(cell("Remark", 1), "x");
    expect(rows()).toEqual([{ qty: 1, remark: "x" }]);
    await user.clear(cell("Remark", 1));
    expect(rows()).toEqual([]);

    // Typing the same again changes nothing; another value or none makes a row.
    onRows.mockClear();
    await user.clear(cell("Quantity", 1));
    expect(rows()).toEqual([{ qty: null }]);
    await user.type(cell("Quantity", 1), "1");
    expect(rows()).toEqual([]);
    await user.type(cell("Quantity", 1), "2");
    expect(rows()).toEqual([{ qty: "12" }]);
  });

  it("ticks a new row's box that starts ticked, and keeps what is emptied on purpose", async () => {
    // A box has no empty state: unticked would say the opposite of what is stored.
    const def: FieldDef = {
      ...LINES,
      options: {
        fields: [
          ...COLUMNS,
          { name: "fragile", type: "check", label: "Fragile", default: true },
          { name: "colour", type: "data", label: "Colour", default: "Green" },
        ],
      },
    };
    const { user, onRows, rows } = setup([], { def, viewColumns: [] });
    expect(cell("Fragile", 1)).toBeChecked();
    expect(cell("Colour", 1)).toHaveValue("Green");
    expect(onRows).not.toHaveBeenCalled();
    await user.type(cell("Remark", 1), "x");
    expect(rows()).toEqual([{ fragile: true, colour: "Green", remark: "x" }]);
    await user.click(cell("Fragile", 1));
    await user.clear(cell("Colour", 1));
    expect(rows()).toEqual([{ fragile: false, colour: null, remark: "x" }]);
  });

  it("scrolls a cell the keyboard reaches clear of the row actions, but not a clicked one", async () => {
    // jsdom lays nothing out: what is asked for is all there is to see.
    const scrolled: Element[] = [];
    const before = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this);
    };
    try {
      const { user } = setup([DESK, CHAIR]);
      await user.click(cell("Quantity", 1));
      await user.keyboard("1");
      // Only Tab moves the table: typing does not, and neither does a click.
      expect(scrolled).toEqual([]);
      await user.tab();
      expect(scrolled.at(-1)).toBe(cell("Rate", 1));
      await user.keyboard("{Enter}");
      expect(scrolled.at(-1)).toBe(cell("Rate", 2));
    } finally {
      Element.prototype.scrollIntoView = before;
    }
  });

  it("goes down a row with Enter, up with Shift+Enter, and starts one row only", async () => {
    const { user, onRows } = setup([DESK, CHAIR]);
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Enter}");
    expect(cell("Quantity", 2)).toHaveFocus();
    await user.keyboard("{Shift>}{Enter}{/Shift}");
    expect(cell("Quantity", 1)).toHaveFocus();
    await user.keyboard("{Enter}{Enter}");
    await waitFor(() => expect(cell("Item", 3)).toHaveFocus());
    await user.keyboard("{Tab}{Enter}");
    expect(screen.queryByLabelText("Quantity row 4")).not.toBeInTheDocument();
    expect(onRows).not.toHaveBeenCalled();
  });

  it("moves between rows with the arrows", async () => {
    const { user } = setup([DESK, CHAIR]);
    await user.click(cell("Rate", 1));
    await user.keyboard("{ArrowDown}");
    expect(cell("Rate", 2)).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(cell("Rate", 2)).toHaveFocus();
    await user.keyboard("{ArrowUp}");
    expect(cell("Rate", 1)).toHaveFocus();
  });

  it("empties a cell to null, whatever its type", async () => {
    const { user, rows } = setup([{ ...DESK, remark: "x" }], { viewColumns: [] });
    await screen.findByText("Oak desk");
    await user.clear(cell("Rate", 1));
    await user.clear(cell("Remark", 1));
    expect(rows()).toEqual([{ ...DESK, rate: null, remark: null }]);
  });

  it("opens the search with Enter on an empty item, and only there", async () => {
    const { user } = setup([{ ...DESK, item: null }, CHAIR]);
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Shift>}{Tab}{/Shift}");
    expect(cell("Item", 1)).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(cell("Item", 1)).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("oak");
    expect(await screen.findByRole("option", { name: /Oak desk/ })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("option")).not.toBeInTheDocument());

    // An item that is there does not stand in the way of the next row.
    await user.click(cell("Quantity", 2));
    await user.keyboard("{Shift>}{Tab}{/Shift}{Enter}");
    await waitFor(() => expect(cell("Item", 3)).toHaveFocus());
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
  });

  it("leaves the arrows to a date", async () => {
    const day: FieldDef = { name: "day", type: "date", label: "Day" };
    const { user } = setup([{ day: "2026-03-01" }, { day: "2026-03-02" }], {
      def: { ...LINES, options: { fields: [day] } },
      viewColumns: [],
    });
    await user.click(cell("Day", 1));
    await user.keyboard("{ArrowDown}");
    expect(cell("Day", 1)).toHaveFocus();
  });

  it("opens the row for a text with line breaks, which a cell would swallow", async () => {
    registerDefaultWidgets(frontendRegistry);
    const text = "Handle with care.\nThis side up.";
    const { user, onRows } = setup([{ ...DESK, remark: text }], { viewColumns: [] });
    await user.click(cell("Remark", 1));
    const sheet = await screen.findByRole("dialog");
    expect(within(sheet).getByLabelText("Remark")).toHaveValue(text);
    expect(onRows).not.toHaveBeenCalled();
  });

  it("leaves Ctrl+Alt alone: AltGr types letters with it", async () => {
    const { user, onRows } = setup([DESK, CHAIR]);
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Control>}{Alt>}{ArrowDown}{Enter}{/Alt}{/Control}");
    expect(onRows).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("tells screen readers which cells have to be filled in", () => {
    setup([DESK]);
    expect(cell("Quantity", 1)).toHaveAttribute("aria-required", "true");
    expect(cell("Rate", 1)).not.toHaveAttribute("aria-required", "true");
  });

  it("skips computed columns with Tab", async () => {
    const { user } = setup([DESK, CHAIR]);
    await user.click(cell("Rate", 1));
    await user.tab();
    expect(cell("Item", 2)).toHaveFocus();
  });
});

describe("undoing", () => {
  it("gives a cell back what was in it, once per visit", async () => {
    const { user, rows } = setup([DESK]);
    await user.click(cell("Quantity", 1));
    await user.clear(cell("Quantity", 1));
    await user.keyboard("77");
    expect(rows()?.[0]).toMatchObject({ qty: "77" });
    await user.keyboard("{Escape}");
    expect(rows()?.[0]).toMatchObject({ qty: "2" });
    expect(cell("Quantity", 1)).toHaveFocus();
  });

  it("does not go behind what was there when the cell was entered again", async () => {
    const { user, rows } = setup([DESK]);
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Control>}a{/Control}5{Tab}{Shift>}{Tab}{/Shift}8{Escape}");
    expect(rows()?.[0]).toMatchObject({ qty: "5" });
  });

  it("takes no input while the document is saved, and does not go behind the save", async () => {
    const onRows = vi.fn<(rows: Row[]) => void>();
    const user = userEvent.setup();
    const grid = (busy: boolean) => <Harness initial={[DESK]} onRows={onRows} disabled={busy} />;
    const { rerender } = render(grid(false));
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Control>}a{/Control}5");

    rerender(grid(true));
    expect(cell("Quantity", 1)).toBeDisabled();
    rerender(grid(false));
    expect(cell("Quantity", 1)).toBeEnabled();
    // The browser keeps the focus in the cell or the form gives it back.
    fireEvent.keyDown(cell("Quantity", 1), { key: "Escape" });
    expect(onRows.mock.lastCall?.[0]).toEqual([{ ...DESK, qty: "5" }]);
  });

  it("takes an untouched new row away again", async () => {
    const { user, onRows } = setup([DESK]);
    await user.click(screen.getByRole("button", { name: "Add row" }));
    await waitFor(() => expect(cell("Item", 2)).toHaveFocus());
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText("Item row 2")).not.toBeInTheDocument();
    expect(cell("Item", 1)).toHaveFocus();
    expect(onRows).not.toHaveBeenCalled();
  });
});

describe("row commands", () => {
  it("duplicates without the id and what the server computes", async () => {
    const { user, rows } = setup([DESK, CHAIR]);
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Control>}d{/Control}");
    expect(rows()).toEqual([DESK, { item: "i-desk", qty: "2", rate: "100" }, CHAIR]);
    expect(cell("Quantity", 2)).toHaveFocus();
  });

  it("moves a row and stays in it", async () => {
    const { user, rows } = setup([DESK, CHAIR]);
    await user.click(cell("Rate", 2));
    await user.keyboard("{Alt>}{ArrowUp}{/Alt}");
    expect(rows()).toEqual([CHAIR, DESK]);
    expect(cell("Rate", 1)).toHaveFocus();
    expect(cell("Rate", 1)).toHaveValue("50");
    expect(screen.getByText("Row 2 moved to position 1.")).toBeInTheDocument();
  });

  it("removes a row and goes to its neighbour, from the last one to a fresh row", async () => {
    const { user, rows } = setup([DESK, CHAIR]);
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Control>}{Shift>}{Backspace}{/Shift}{/Control}");
    expect(rows()).toEqual([CHAIR]);
    expect(cell("Quantity", 1)).toHaveFocus();
    await user.keyboard("{Control>}{Shift>}{Backspace}{/Shift}{/Control}");
    expect(rows()).toEqual([]);
    expect(screen.getByRole("button", { name: "Add row" })).toHaveFocus();
  });

  it("keeps the focus in its row while rows without an id move and go", async () => {
    const lines = ["1", "2", "3"].map((qty) => ({ item: "i-desk", qty }));
    const { user, rows } = setup(lines);
    // The control itself is the row's identity: a row that is known by its
    // place would hand it to its neighbour.
    const second = cell("Quantity", 2);
    const third = cell("Quantity", 3);
    await user.click(third);
    await user.keyboard("{Alt>}{ArrowUp}{/Alt}");
    expect(rows()?.map(({ qty }) => qty)).toEqual(["1", "3", "2"]);
    expect(cell("Quantity", 2)).toBe(third);
    expect(third).toHaveFocus();

    await user.click(cell("Quantity", 1));
    await user.keyboard("{Control>}{Shift>}{Backspace}{/Shift}{/Control}");
    expect(rows()?.map(({ qty }) => qty)).toEqual(["3", "2"]);
    expect(cell("Quantity", 1)).toBe(third);
    expect(cell("Quantity", 2)).toBe(second);
    expect(third).toHaveFocus();
    expect(screen.getByText("Row 1 removed.")).toBeInTheDocument();
  });

  it("does nothing to a row that is not in the document yet but remove it", async () => {
    const { user, onRows } = setup([DESK]);
    await user.click(screen.getByRole("button", { name: "Add row" }));
    await waitFor(() => expect(cell("Item", 2)).toHaveFocus());
    await user.keyboard("{Control>}d{/Control}{Alt>}{ArrowUp}{/Alt}");
    expect(cell("Item", 2)).toHaveFocus();
    await user.keyboard("{Control>}{Shift>}{Backspace}{/Shift}{/Control}");
    expect(screen.queryByLabelText("Item row 2")).not.toBeInTheDocument();
    expect(onRows).not.toHaveBeenCalled();
  });

  it("offers the same commands in a menu, by mouse and with Shift+F10", async () => {
    const { user, rows } = setup([DESK, CHAIR]);
    await user.click(screen.getByRole("button", { name: "Actions for row 1" }));
    await user.click(await screen.findByRole("menuitem", { name: /Move down/ }));
    expect(rows()).toEqual([CHAIR, DESK]);

    await user.click(cell("Quantity", 1));
    await user.keyboard("{Shift>}{F10}{/Shift}");
    await user.click(await screen.findByRole("menuitem", { name: /Remove/ }));
    expect(rows()).toEqual([DESK]);
  });

  it("does not offer a move where there is no room", async () => {
    const { user, onRows } = setup([DESK]);
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Alt>}{ArrowUp}{ArrowDown}{/Alt}");
    expect(onRows).not.toHaveBeenCalled();
    await user.keyboard("{Shift>}{F10}{/Shift}");
    for (const name of [/Move up/, /Move down/]) {
      expect(await screen.findByRole("menuitem", { name })).toHaveAttribute("aria-disabled");
    }
  });

  it("moves a row that is dragged by its number", () => {
    const { rows } = setup([DESK, CHAIR]);
    const dataTransfer = { setData: vi.fn(), effectAllowed: "" };
    const lines = screen.getAllByRole("row").slice(1);
    const handle = within(lines[1] as HTMLElement).getByRole("rowheader");
    fireEvent.dragStart(handle.closest("[data-drag-handle]") ?? handle, { dataTransfer });
    fireEvent.dragOver(lines[0] as HTMLElement, { dataTransfer });
    fireEvent.drop(lines[0] as HTMLElement, { dataTransfer });
    expect(rows()).toEqual([CHAIR, DESK]);
  });

  it("opens the row with every column, the ones outside the grid too", async () => {
    const { user, rows } = setup([DESK]);
    expect(screen.queryByLabelText(/^Remark/)).not.toBeInTheDocument();
    await user.click(cell("Quantity", 1));
    await user.keyboard("{Alt>}{Enter}{/Alt}");
    const sheet = await screen.findByRole("dialog");
    await user.type(within(sheet).getByLabelText("Remark"), "fragile");
    await user.keyboard("{Escape}");
    expect(rows()?.[0]).toMatchObject({ remark: "fragile" });
    await waitFor(() => expect(cell("Quantity", 1)).toHaveFocus());
  });
});

describe("what a row shows", () => {
  it("shows computed columns as text and titles instead of ids", async () => {
    setup([DESK]);
    expect(await screen.findByText("Oak desk")).toBeInTheDocument();
    expect(screen.queryByText("i-desk")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Amount row 1")).not.toBeInTheDocument();
    expect(screen.getByText("200")).toBeInTheDocument();
  });

  it("marks computed cells as read-only", () => {
    setup([DESK]);
    expect(screen.getByRole("cell", { name: "200" })).toHaveAttribute("aria-readonly", "true");
    expect(cell("Rate", 1).closest("td")).not.toHaveAttribute("aria-readonly");
  });

  it("shows amounts in the document's currency", () => {
    const price: FieldDef = { name: "price", type: "currency", label: "Price" };
    const fee: FieldDef = { ...price, name: "fee", label: "Fee", read_only: true };
    setup([{ price: "12.5", fee: "3" }], {
      def: { ...LINES, options: { fields: [price, fee] } },
      viewColumns: [],
      formValues: { currency_code: "EUR" },
      locale: "en",
    });
    expect(cell("Price", 1)).toHaveValue("€12.50");
    expect(screen.getByText("€3.00")).toBeInTheDocument();
  });

  it("lets the total that counts stand out, wherever it is", () => {
    const totals = ["net", "grand", "open"].map((name) => ({
      name,
      type: "currency",
      label: name,
    }));
    setup([DESK], { totals, headlineTotal: "grand", formValues: { grand: "7" } });
    const region = within(screen.getByRole("region", { name: "Totals" }));
    expect(region.getAllByRole("strong").map((text) => text.textContent)).toEqual(["grand", "7"]);
  });

  it("says so, neutrally, when the linked record may not be read", async () => {
    setup([{ ...DESK, item: "i-secret" }], { readOnly: true });
    expect(await screen.findByText("Not available")).toBeInTheDocument();
    expect(screen.queryByText("i-secret")).not.toBeInTheDocument();
  });

  it("is a plain table without commands when the document is locked", async () => {
    const { user, onRows } = setup([DESK, CHAIR], { readOnly: true });
    expect(screen.getByRole("table", { name: "Lines" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add row" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open row 1" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(onRows).not.toHaveBeenCalled();
  });

  it("names row and column of a problem, also of a column that is not in the grid", () => {
    setup([DESK, CHAIR], {
      rowErrors: [undefined, { qty: "Quantity is required", remark: "Too long" }],
    });
    expect(cell("Quantity", 2)).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText(/Row 2: Quantity is required/)).toBeInTheDocument();
    expect(screen.getByText(/Row 2, Remark: Too long/)).toBeInTheDocument();
    expect(cell("Quantity", 1)).not.toHaveAttribute("aria-invalid", "true");
  });

  it("leads from a problem without a cell of its own to the row's sheet", async () => {
    const { user } = setup([DESK, CHAIR], {
      rowErrors: [undefined, { qty: "Quantity is required", remark: "Too long" }],
    });
    // Row 1 has none, and the quantity can be corrected where it is.
    await user.click(screen.getByRole("button", { name: "Open row 2" }));
    const sheet = await screen.findByRole("dialog");
    expect(within(sheet).getByLabelText("Remark")).toHaveValue("");
    expect(within(sheet).getByText("Too long")).toBeInTheDocument();
  });
});

describe("many rows", () => {
  it("renders only the row that is typed into, though every row object is new", async () => {
    async function callsPerKey(count: number): Promise<number> {
      const asked = vi.fn(columnExtras);
      const many = Array.from({ length: count }, (_, index) => ({ ...DESK, id: `l${index}` }));
      function Copying() {
        const [rows, setRows] = useState<Row[]>(many);
        const copies = rows.map((row) => ({ ...row }));
        return (
          <TableWidget
            def={LINES}
            value={copies}
            onChange={(next) => setRows(next as Row[])}
            viewColumns={VIEW}
            columnExtras={asked}
          />
        );
      }
      const user = userEvent.setup();
      const { unmount } = render(<Copying />);
      await screen.findAllByText("Oak desk");
      await user.click(cell("Quantity", 1));
      asked.mockClear();
      await user.keyboard("5");
      const calls = asked.mock.calls.length;
      unmount();
      return calls;
    }
    const alone = await callsPerKey(1);
    expect(alone).toBeGreaterThan(0);
    expect(await callsPerKey(20)).toBe(alone);
  });
});
