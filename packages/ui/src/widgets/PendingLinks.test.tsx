// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { type FieldDef, frontendRegistry } from "@justerp/engine";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { registerDefaultWidgets } from "./defaults.js";
import { DynamicLinkWidget } from "./DynamicLinkWidget.js";
import { clearLinkLabelCache } from "./link-labels.js";
import { type LinkOption, LinkWidget } from "./LinkWidget.js";
import { LINK_ANSWER_MS, PendingLinks } from "./pending-links.js";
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
  const latest: {
    rows: Row[];
    replace: (rows: Row[]) => void;
    /** Takes the table off the page and puts it back, as a tab does. */
    show: (shown: boolean) => void;
  } = { rows: initial, replace: () => undefined, show: () => undefined };
  const extras = {
    onSearch: search.onSearch,
    loadLabel: (id: string) => Promise.resolve(ITEMS.find((item) => item.id === id)?.label ?? null),
    searchDelay,
  };
  const columnExtras = (column: FieldDef): object => (column.type === "link" ? extras : {});
  function Harness() {
    const [rows, setRows] = useState(initial);
    const [shown, setShown] = useState(true);
    latest.replace = setRows;
    latest.show = setShown;
    return (
      <PendingLinksScope links={links}>
        {shown && (
          <TableWidget
            def={LINES}
            value={rows}
            onChange={(next) => {
              latest.rows = next as Row[];
              setRows(next as Row[]);
            }}
            columnExtras={columnExtras}
          />
        )}
        <button type="button">Elsewhere</button>
      </PendingLinksScope>
    );
  }
  const { unmount: leave } = render(<Harness />);
  return { user: userEvent.setup(), search, links, latest, leave };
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

describe("clicking away from the open search", () => {
  const clickAway = (user: UserEvent): Promise<void> =>
    user.click(screen.getByRole("button", { name: "Elsewhere" }));

  it("goes on with the text while the search runs, and leaves the focus there", async () => {
    const { user, search, latest } = setupGrid([RED]);
    await typeItem(user, 1, "bolt");
    await clickAway(user);
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(cell("Item", 1)).toHaveTextContent("bolt");
    await search.answer();
    expect(latest.rows).toEqual([{ ...RED, item: "i-bolt" }]);
    expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
  });

  const elsewhere = (): HTMLElement => screen.getByRole("button", { name: "Elsewhere" });

  /** Opens the list with `text` typed and its matches on the screen. */
  async function showMatches(text: string) {
    const grid = setupGrid([{ ...RED, item: "i-bolt" }]);
    await typeItem(grid.user, 1, text);
    await waitFor(() => expect(grid.search.onSearch).toHaveBeenCalled());
    await grid.search.answer();
    await screen.findAllByRole("option");
    return grid;
  }

  it.each([
    ["click", "[MouseLeft]"],
    ["right-click", "[MouseRight]"],
    ["tap", "[TouchA]"],
  ])("a %s takes none of several matches, though one is marked", async (_, keys) => {
    const { user, search, latest } = await showMatches("widget");
    expect(screen.getByRole("option", { selected: true })).toHaveTextContent("Widget red");
    await user.pointer({ keys, target: elsewhere() });
    await search.answer();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(latest.rows).toEqual([{ ...RED, item: "i-bolt" }]);
    expect(cell("Item", 1)).toHaveTextContent("widget");
    expect(cell("Item", 1)).toHaveAccessibleDescription(/“widget” matches several records/);
  });

  it("fills in the only match when a word of its name begins like the text", async () => {
    const { user, search, latest } = await showMatches("blu");
    await clickAway(user);
    await search.answer();
    expect(latest.rows).toEqual([{ ...RED, item: "i-blue" }]);
  });

  it("leaves nothing behind when the row goes away under the open search", async () => {
    const { user, search, links, latest } = setupGrid([RED, BLUE]);
    await typeItem(user, 1, "bolt");
    act(() => latest.replace([BLUE]));
    await search.answer();
    expect(links.all().size).toBe(0);
    expect(cell("Item", 1)).toHaveTextContent("Widget blue");
  });

  it("a finger that only scrolls leaves the search open", async () => {
    const { user, links } = await showMatches("widget");
    await user.pointer({ keys: "[TouchA>]", target: elsewhere() });
    // The browser takes the finger over for scrolling: there is no click.
    fireEvent.pointerCancel(elsewhere(), { pointerType: "touch" });
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Search Item" })).toHaveValue("widget");
    expect(links.all().size).toBe(0);
  });

  it("changes nothing when nothing was typed", async () => {
    const { user, links, latest } = setupGrid([RED]);
    await user.click(cell("Item", 1));
    await clickAway(user);
    expect(latest.rows).toEqual([RED]);
    expect(links.all().size).toBe(0);
  });
});

describe("a table that is not on the page when the answer comes", () => {
  it("writes with the rows it has by then, not with those of the search", async () => {
    const { user, search, latest } = setupGrid([RED, BLUE]);
    await typeItem(user, 1, "bolt{Tab}");
    act(() => latest.show(false));
    act(() => latest.show(true));
    await user.clear(cell("Quantity", 2));
    await user.type(cell("Quantity", 2), "77");
    await search.answer();
    expect(latest.rows).toEqual([
      { ...RED, item: "i-bolt" },
      { ...BLUE, qty: "77" },
    ]);
  });

  it("writes nothing while it is away, and has the text when it is back", async () => {
    const { user, search, links, latest } = setupGrid([RED]);
    await typeItem(user, 1, "bolt{Tab}");
    act(() => latest.show(false));
    await search.answer();
    expect(latest.rows).toEqual([RED]);
    await expect(links.settled()).resolves.toBe("open");
    act(() => latest.show(true));
    expect(cell("Item", 1)).toHaveTextContent("bolt");
    expect(screen.getByRole("alert")).toHaveTextContent("“bolt” could not be looked up");
  });
});

it("leaving the page ends the searches and whatever waits for them", async () => {
  const { user, links, leave } = setupGrid([RED]);
  await typeItem(user, 1, "bolt{Tab}");
  const waited = links.settled();
  leave();
  await expect(waited).resolves.toBe("taken_back");
  expect(links.all().size).toBe(0);
});

describe("waiting for the searches", () => {
  const PLACE = { field: "customer" };
  const never = (): Promise<LinkOption[]> => new Promise(() => undefined);

  it("a search that is taken back does not count as answered", async () => {
    const links = new PendingLinks();
    links.ask(PLACE, { text: "bolt", value: null, search: never });
    const waited = links.settled();
    links.cancelAll();
    // Even if somebody types again at once.
    links.ask(PLACE, { text: "widget", value: null, search: never });
    await expect(waited).resolves.toBe("taken_back");
    links.cancelAll();
  });

  it("can be ended without touching what was typed", async () => {
    const links = new PendingLinks();
    links.ask(PLACE, { text: "bolt", value: null, search: never });
    const waited = links.settled();
    links.stopWaiting();
    await expect(waited).resolves.toBe("taken_back");
    expect(links.get(PLACE)?.state).toBe("searching");
    links.cancelAll();
  });

  it("ends in “could not be looked up” when no answer comes", async () => {
    vi.useFakeTimers();
    onTestFinished(() => {
      vi.useRealTimers();
    });
    const links = new PendingLinks();
    let asked: AbortSignal | undefined;
    links.ask(PLACE, {
      text: "bolt",
      value: null,
      search: (_, signal) => {
        asked = signal;
        return never();
      },
    });
    const waited = links.settled();
    vi.advanceTimersByTime(LINK_ANSWER_MS - 1);
    expect(links.get(PLACE)?.state).toBe("searching");
    vi.advanceTimersByTime(1);
    expect(links.get(PLACE)?.state).toBe("failed");
    expect(asked?.aborted).toBe(true);
    await expect(waited).resolves.toBe("open");
  });

  it("asks the owner once more before it writes", async () => {
    const links = new PendingLinks();
    const write = vi.fn();
    let value: string | null = null;
    links.own("customer", { read: () => value, write });
    links.ask(PLACE, { text: "bolt", value, search: (text) => Promise.resolve(matching(text)) });
    // Changed a moment before the answer, and not on the page yet.
    value = "i-red";
    await expect(links.settled()).resolves.toBe("taken_back");
    expect(write).not.toHaveBeenCalled();
    expect(links.all().size).toBe(0);
  });

  it("asking again for the same place ends the search before it", () => {
    const links = new PendingLinks();
    const signals: AbortSignal[] = [];
    const search = (_: string, signal: AbortSignal): Promise<LinkOption[]> => {
      signals.push(signal);
      return never();
    };
    links.ask(PLACE, { text: "bolt", value: null, search });
    links.ask(PLACE, { text: "widget", value: null, search });
    expect(signals.map(({ aborted }) => aborted)).toEqual([true, false]);
    links.cancelAll();
  });
});

describe("a name without a clear match", () => {
  it("marks a new row that holds nothing else, and Enter starts the next one", async () => {
    const { user, search } = setupGrid([]);
    await typeItem(user, 1, "zzz{Tab}{Enter}");
    expect(cell("Item", 2)).toHaveFocus();
    await search.answer();
    expect(screen.getByRole("alert")).toHaveTextContent(/Row 1.*Nothing matches “zzz”/);
  });

  it("does not take the only match when it is something else", async () => {
    const { user, search, latest } = setupGrid([RED]);
    await typeItem(user, 1, "olt{Tab}");
    await search.answer();
    expect(screen.getByRole("alert")).toHaveTextContent("“olt” is not the whole name or code");
    expect(latest.rows).toEqual([RED]);
  });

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
    await expect(links.settled()).resolves.toBe("open");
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

  it("a dynamic link forgets the name when another entity is chosen", async () => {
    const search = heldSearch();
    const onChange = vi.fn();
    const targets = ["Customer", "Supplier"].map((key) => ({ key, label: key }));
    function Harness() {
      const [value, setValue] = useState<unknown>(null);
      return (
        <DynamicLinkWidget
          def={{ name: "party", type: "dynamic_link", label: "Party" }}
          value={value}
          onChange={(next) => {
            onChange(next);
            setValue(next);
          }}
          targets={targets}
          onSearchTarget={(_, text) => search.onSearch(text)}
          searchDelay={0}
        />
      );
    }
    render(<Harness />);
    const user = userEvent.setup();
    const [entity, party] = screen.getAllByRole("combobox");
    act(() => party?.focus());
    await user.keyboard("bolt{Tab}");
    if (entity !== undefined) await user.click(entity);
    await user.click(await screen.findByRole("option", { name: "Supplier" }));
    await search.answer();
    expect(onChange).toHaveBeenCalledExactlyOnceWith({ target: "Supplier", id: "" });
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

  it("a tap beside a phone's search sheet keeps the name", async () => {
    onPhone();
    const { user, search, onChange } = setupField();
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.type(screen.getByRole("combobox", { name: "Search Customer" }), "bolt");
    const beside = screen.getByRole("dialog").previousElementSibling;
    if (beside === null) throw new Error("the sheet has nothing behind it");
    await user.click(beside);
    await search.answer();
    expect(onChange).toHaveBeenCalledExactlyOnceWith("i-bolt");
  });

  it("a tap beside a phone's search sheet takes none of several matches", async () => {
    onPhone();
    const { user, search, onChange } = setupField();
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.type(screen.getByRole("combobox", { name: "Search Customer" }), "widget");
    await waitFor(() => expect(search.onSearch).toHaveBeenCalled());
    await search.answer();
    expect(await screen.findAllByRole("option")).toHaveLength(2);
    const beside = screen.getByRole("dialog").previousElementSibling;
    if (beside === null) throw new Error("the sheet has nothing behind it");
    await user.pointer({ keys: "[TouchA]", target: beside });
    await search.answer();
    expect(onChange).not.toHaveBeenCalled();
    const field = screen.getByRole("combobox", { name: "Customer" });
    expect(field).toHaveTextContent("widget");
    expect(field).toBeInvalid();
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
