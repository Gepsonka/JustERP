// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { type FieldDef, frontendRegistry } from "@justerp/engine";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { registerDefaultWidgets } from "./defaults.js";
import { clearLinkLabelCache } from "./link-labels.js";
import { type LinkOption, LinkWidget } from "./LinkWidget.js";
import { PendingLinks } from "./pending-links.js";
import { PendingLinksScope } from "./PendingLinksScope.js";
import { TableWidget } from "./TableWidget.js";

const ITEMS: LinkOption[] = [
  { id: "i-red", label: "Widget red", name: "ITEM-1" },
  { id: "i-blue", label: "Widget blue", name: "ITEM-2" },
  { id: "i-bolt", label: "Bolt", name: "ITEM-3" },
];
const matching = (text: string): LinkOption[] =>
  ITEMS.filter(({ label }) => label.toLowerCase().includes(text.toLowerCase()));

/** A search that answers when the test says so, and not a moment earlier. */
function heldSearch() {
  const waiting: { text: string; resolve: () => void; reject: () => void }[] = [];
  const onSearch = vi.fn(
    (text: string) =>
      new Promise<LinkOption[]>((resolve, reject) => {
        waiting.push({
          text,
          resolve: () => resolve(matching(text)),
          reject: () => reject(new Error("offline")),
        });
      }),
  );
  const settle = async (how: "resolve" | "reject"): Promise<void> => {
    await act(async () => {
      for (const search of waiting.splice(0)) search[how]();
      await Promise.resolve();
    });
  };
  return { onSearch, answer: () => settle("resolve"), fail: () => settle("reject") };
}

const LINES: FieldDef = {
  name: "lines",
  type: "table",
  label: "Lines",
  options: {
    fields: [
      { name: "item", type: "link", label: "Item", required: true, options: { target: "x.Item" } },
      { name: "qty", type: "decimal", label: "Quantity" },
      { name: "rate", type: "decimal", label: "Rate" },
    ],
  },
};
const RED = { id: "l1", item: "i-red", qty: "1", rate: "10" };
const BLUE = { id: "l2", item: "i-blue", qty: "2", rate: "20" };

type Row = Record<string, unknown>;

function setupGrid(initial: Row[], searchDelay = 0) {
  const search = heldSearch();
  const links = new PendingLinks();
  const latest: { rows: Row[]; replace: (rows: Row[]) => void } = {
    rows: initial,
    replace: () => undefined,
  };
  const extras = {
    onSearch: search.onSearch,
    loadLabel: (id: string) => Promise.resolve(ITEMS.find((item) => item.id === id)?.label ?? null),
    searchDelay,
  };
  const columnExtras = (column: FieldDef): object => (column.type === "link" ? extras : {});
  function Harness() {
    const [rows, setRows] = useState(initial);
    latest.replace = setRows;
    return (
      <PendingLinksScope links={links}>
        <TableWidget
          def={LINES}
          value={rows}
          onChange={(next) => {
            latest.rows = next as Row[];
            setRows(next as Row[]);
          }}
          columnExtras={columnExtras}
        />
        <button type="button">Elsewhere</button>
      </PendingLinksScope>
    );
  }
  render(<Harness />);
  return { user: userEvent.setup(), search, links, latest };
}

const cell = (column: string, row: number): HTMLElement =>
  screen.getByLabelText(`${column} row ${row}`);

async function typeItem(user: UserEvent, row: number, text: string): Promise<void> {
  act(() => cell("Item", row).focus());
  await user.keyboard(text);
}

beforeEach(() => {
  registerDefaultWidgets(frontendRegistry);
  clearLinkLabelCache();
});

describe("a name typed faster than the search answers", () => {
  // Every moment the answer can come at, not a few delays: after the name, and
  // after each key that follows it.
  const KEYS = ["{Tab}", "5", "{Tab}", "1", "0", ".", "5", "{Enter}"];
  it.each(Array.from({ length: KEYS.length + 1 }, (_, at) => at))(
    "ends in the same row when the answer comes after %i more keys",
    async (at) => {
      const { user, search, latest } = setupGrid([]);
      await typeItem(user, 1, "widget red");
      for (const [index, key] of KEYS.entries()) {
        if (index === at) await search.answer();
        await user.keyboard(key);
      }
      await search.answer();
      await waitFor(() => expect(latest.rows).toEqual([{ item: "i-red", qty: "5", rate: "10.5" }]));
      expect(cell("Item", 1)).toHaveTextContent("Widget red");
      expect(cell("Item", 2)).toHaveFocus();
    },
  );

  it("fills several rows while all their searches are open", async () => {
    const { user, search, latest } = setupGrid([]);
    await typeItem(user, 1, "widget red{Tab}5{Tab}1{Enter}");
    await user.keyboard("bolt{Tab}6{Tab}2{Enter}");
    await user.keyboard("widget blue{Tab}7");
    await search.answer();
    expect(latest.rows).toEqual([
      { item: "i-red", qty: "5", rate: "1" },
      { item: "i-bolt", qty: "6", rate: "2" },
      { item: "i-blue", qty: "7" },
    ]);
    expect(cell("Quantity", 3)).toHaveFocus();
  });

  it("shows the typed text until the record is there", async () => {
    const { user, search } = setupGrid([RED]);
    await typeItem(user, 1, "bolt{Enter}");
    expect(cell("Item", 1)).toHaveTextContent("bolt");
    expect(cell("Item", 1)).toHaveAttribute("aria-busy", "true");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await search.answer();
    expect(cell("Item", 1)).toHaveTextContent("Bolt");
    expect(cell("Item", 1)).not.toHaveAttribute("aria-busy");
  });

  it("writes one cell and leaves focus and typing in another row alone", async () => {
    const { user, search, latest } = setupGrid([RED, BLUE]);
    await typeItem(user, 1, "bolt{Enter}");
    await user.click(cell("Rate", 2));
    await user.clear(cell("Rate", 2));
    await user.keyboard("199");
    await search.answer();
    await user.keyboard("9.95");
    expect(cell("Rate", 2)).toHaveFocus();
    expect(latest.rows).toEqual([
      { ...RED, item: "i-bolt" },
      { ...BLUE, rate: "1999.95" },
    ]);
  });

  it("follows the row when it moves", async () => {
    const { user, search, latest } = setupGrid([RED, BLUE]);
    await typeItem(user, 1, "bolt{Tab}");
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    await search.answer();
    expect(latest.rows).toEqual([BLUE, { ...RED, item: "i-bolt" }]);
  });

  it("writes nowhere when the row was removed", async () => {
    const { user, search, links, latest } = setupGrid([RED, BLUE]);
    await typeItem(user, 1, "bolt{Tab}");
    await user.keyboard("{Control>}{Shift>}{Backspace}{/Shift}{/Control}");
    // Gone at once: a text nobody can see must not hold up the save.
    expect(links.all().size).toBe(0);
    await search.answer();
    expect(latest.rows).toEqual([BLUE]);
  });

  it("writes nothing over a cell that changed meanwhile", async () => {
    const { user, search, links, latest } = setupGrid([RED]);
    await typeItem(user, 1, "bolt{Tab}");
    act(() => latest.replace([{ ...RED, item: "i-blue" }]));
    await search.answer();
    expect(latest.rows).toEqual([RED]);
    expect(await screen.findByText("Widget blue")).toBeInTheDocument();
    expect(links.all().size).toBe(0);
  });
});

describe("taking a typed name back", () => {
  it("Escape in the open search ends it", async () => {
    const { user, search, latest } = setupGrid([RED]);
    await typeItem(user, 1, "bolt");
    await waitFor(() => expect(search.onSearch).toHaveBeenCalled());
    await user.keyboard("{Escape}");
    await search.answer();
    expect(latest.rows).toEqual([RED]);
    expect(cell("Item", 1)).toHaveFocus();
    expect(cell("Item", 1)).toHaveTextContent("Widget red");
  });

  it("clicking away from the open search ends it", async () => {
    const { user, search, latest } = setupGrid([RED]);
    await typeItem(user, 1, "bolt");
    await waitFor(() => expect(search.onSearch).toHaveBeenCalled());
    await user.click(screen.getByRole("button", { name: "Elsewhere" }));
    await search.answer();
    expect(latest.rows).toEqual([RED]);
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(cell("Item", 1)).toHaveTextContent("Widget red");
  });

  it("Escape in the cell drops the text, and the new row is empty again", async () => {
    const { user, search, links, latest } = setupGrid([]);
    await typeItem(user, 1, "bolt{Tab}");
    await user.keyboard("{Shift>}{Tab}{/Shift}{Escape}");
    await search.answer();
    expect(latest.rows).toEqual([]);
    expect(links.all().size).toBe(0);
    expect(cell("Item", 1)).toHaveFocus();
    expect(cell("Item", 1)).not.toHaveTextContent("bolt");
  });

  it("typing again takes over from the first search", async () => {
    const { user, search, latest } = setupGrid([]);
    await typeItem(user, 1, "bolt{Tab}{Shift>}{Tab}{/Shift}");
    await user.keyboard("widget blue");
    await search.answer();
    expect(latest.rows).toEqual([]);
    await user.keyboard("{Tab}");
    await search.answer();
    expect(latest.rows).toEqual([{ item: "i-blue" }]);
  });
});

describe("a name without a clear match", () => {
  it.each([
    ["none", "zzz", "answer", /Row 1.*Nothing matches “zzz”/],
    ["several", "widget", "answer", /Row 1.*“widget” matches several records/],
    ["a failed search", "bolt", "fail", /Row 1.*“bolt” could not be looked up/],
  ] as const)("%s: keeps the text and marks the cell", async (_, text, how, message) => {
    const { user, search, links } = setupGrid([]);
    await typeItem(user, 1, `${text}{Tab}5`);
    await search[how]();
    expect(screen.getByRole("alert")).toHaveTextContent(message);
    expect(cell("Item", 1)).toHaveAttribute("aria-invalid", "true");
    expect(cell("Item", 1)).toHaveTextContent(text);
    expect(cell("Quantity", 1)).toHaveFocus();
    await expect(links.settled()).resolves.toBe(false);
  });

  it("says the same when the empty list was on the screen already", async () => {
    const { user, search } = setupGrid([]);
    await typeItem(user, 1, "zzz");
    await waitFor(() => expect(search.onSearch).toHaveBeenCalled());
    await search.answer();
    expect(await screen.findByText("No matches")).toBeInTheDocument();
    await user.keyboard("{Tab}5");
    expect(screen.getByRole("alert")).toHaveTextContent("Nothing matches “zzz”");
    expect(cell("Quantity", 1)).toHaveValue("5");
  });

  it("opens with the text again, and picking clears the message", async () => {
    const { user, search, links, latest } = setupGrid([]);
    await typeItem(user, 1, "widget{Tab}");
    await search.answer();
    search.onSearch.mockClear();
    await user.click(cell("Item", 1));
    expect(screen.getByRole("combobox", { name: "Search Item" })).toHaveValue("widget");
    await waitFor(() => expect(search.onSearch).toHaveBeenCalled());
    await search.answer();
    await user.click(await screen.findByRole("option", { name: /Widget blue/ }));
    expect(latest.rows).toEqual([{ item: "i-blue" }]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(links.all().size).toBe(0);
  });
});

describe("links of the form's header, and phones", () => {
  const CUSTOMER: FieldDef = {
    name: "customer",
    type: "link",
    label: "Customer",
    options: { target: "x.Customer" },
  };

  function setupField() {
    const search = heldSearch();
    const onChange = vi.fn();
    const outside: { set: (value: unknown) => void } = { set: () => undefined };
    function Harness() {
      const [value, setValue] = useState<unknown>(null);
      outside.set = setValue;
      return (
        <>
          <LinkWidget
            def={CUSTOMER}
            value={value}
            onChange={(next) => {
              onChange(next);
              setValue(next);
            }}
            onSearch={search.onSearch}
            searchDelay={0}
          />
          <input aria-label="Reference" />
        </>
      );
    }
    render(<Harness />);
    return { user: userEvent.setup(), search, onChange, outside };
  }

  it("the header link leaves the focus where the person went", async () => {
    const { user, search, onChange } = setupField();
    await user.tab();
    await user.keyboard("bolt{Tab}PO-7");
    await search.answer();
    await user.keyboard("8");
    expect(onChange).toHaveBeenCalledExactlyOnceWith("i-bolt");
    expect(screen.getByLabelText("Reference")).toHaveValue("PO-78");
    expect(screen.getByRole("combobox", { name: "Customer" })).toHaveTextContent("Bolt");
  });

  it("the header link writes nothing over a value that changed meanwhile", async () => {
    const { user, search, onChange, outside } = setupField();
    await user.tab();
    await user.keyboard("bolt{Tab}");
    act(() => outside.set("i-red"));
    await search.answer();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("the header link says under the field what is wrong", async () => {
    const { user, search, onChange } = setupField();
    await user.tab();
    await user.keyboard("widget{Enter}");
    await search.answer();
    expect(screen.getByRole("alert")).toHaveTextContent("“widget” matches several records");
    await user.keyboard("{Backspace}");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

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

  it("a phone's search sheet that is closed writes nothing", async () => {
    onPhone();
    const { user, search, onChange } = setupField();
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.type(screen.getByRole("combobox", { name: "Search Customer" }), "bolt");
    await waitFor(() => expect(search.onSearch).toHaveBeenCalled());
    await user.click(screen.getByRole("button", { name: "Close" }));
    await search.answer();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("a phone's row keeps the typed name when its sheet is closed at once", async () => {
    onPhone();
    const { user, search, latest } = setupGrid([]);
    await user.click(screen.getByRole("button", { name: "Add row" }));
    await user.click(screen.getByRole("combobox", { name: /Item/ }));
    await user.type(screen.getByRole("combobox", { name: "Search Item" }), "bolt{Enter}");
    await user.click(await screen.findByRole("button", { name: "Done" }));
    const row = within(screen.getByRole("group", { name: "Lines" })).getByRole("listitem");
    expect(row).toHaveTextContent("bolt");
    await search.answer();
    expect(latest.rows).toEqual([{ item: "i-bolt" }]);
  });

  it("a phone's closed row that changed meanwhile forgets the typed name", async () => {
    onPhone();
    const { user, search, links, latest } = setupGrid([RED]);
    await user.click(screen.getByRole("button", { name: /Edit row 1/ }));
    await user.click(screen.getByRole("combobox", { name: /Item/ }));
    await user.type(screen.getByRole("combobox", { name: "Search Item" }), "bolt{Enter}");
    await user.click(await screen.findByRole("button", { name: "Done" }));
    expect(links.all().size).toBe(1);
    act(() => latest.replace([{ ...RED, item: "i-blue" }]));
    expect(links.all().size).toBe(0);
    await search.answer();
    expect(latest.rows).toEqual([RED]);
  });
});
