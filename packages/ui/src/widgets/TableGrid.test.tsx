// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef, LayoutNode } from "@justerp/engine";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { type ComponentProps, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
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

  it("marks computed cells as read-only, by shade and for screen readers", () => {
    setup([DESK]);
    const computed = screen.getByText("200").closest("td");
    expect(computed).toHaveAttribute("aria-readonly", "true");
    expect(computed).toHaveClass("bg-muted");
    expect(cell("Rate", 1).closest("td")).not.toHaveClass("bg-muted");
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
