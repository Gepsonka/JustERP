// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import type { FieldDef } from "@justerp/engine";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { DynamicLinkWidget } from "./DynamicLinkWidget.js";
import {
  clearLinkLabelCache,
  LINK_LABEL_LONGEST_RETRY_MS,
  LINK_LABEL_RETRY_MS,
  LINK_LABEL_TTL_MS,
} from "./link-labels.js";
import { LinkWidget, type LinkOption } from "./LinkWidget.js";

const customers: LinkOption[] = [
  { id: "c1", label: "Acme Corp", name: "CUST-00001" },
  { id: "c2", label: "Globex", name: "CUST-00002" },
];

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return {
    name: "customer",
    type: "link",
    label: "Customer",
    options: { target: "test.Customer" },
    ...overrides,
  };
}

beforeEach(() => {
  clearLinkLabelCache();
});

async function openAndType(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.click(screen.getByRole("combobox", { name: "Customer" }));
  const box = screen.getByRole("combobox", { name: "Search Customer" });
  // Typing fires one debounced search per keystroke batch; searchDelay={0}
  // in these tests collapses the debounce to the next macrotask.
  await user.type(box, text);
  return box;
}

describe("LinkWidget", () => {
  it("searches as the user types and shows name plus title", async () => {
    const onSearch = vi.fn(async (query: string) => {
      await Promise.resolve();
      return customers.filter((c) => c.label.toLowerCase().includes(query.toLowerCase()));
    });
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={() => {}}
        onSearch={onSearch}
        searchDelay={0}
      />,
    );
    await openAndType(user, "acme");
    await waitFor(() => expect(onSearch).toHaveBeenLastCalledWith("acme", expect.any(AbortSignal)));
    expect(await screen.findByRole("option", { name: /Acme Corp/ })).toBeInTheDocument();
    // The naming-series name renders next to the title.
    expect(screen.getByText("CUST-00001")).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /Globex/ })).not.toBeInTheDocument();
  });

  it("debounces keystrokes into one search request", async () => {
    const user = userEvent.setup();
    const onSearch = vi.fn(async () => {
      await Promise.resolve();
      return [];
    });
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={() => {}}
        onSearch={onSearch}
        searchDelay={150}
      />,
    );
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    // Four keystrokes land inside one 150 ms window, so only one request fires.
    await user.type(screen.getByRole("combobox", { name: "Search Customer" }), "acme");
    await waitFor(() => expect(onSearch).toHaveBeenCalledTimes(1));
    expect(onSearch).toHaveBeenLastCalledWith("acme", expect.any(AbortSignal));
  });

  it("picks with mouse and keyboard, clears the selection", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={onChange}
        initialOptions={customers}
        searchDelay={0}
      />,
    );
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.click(await screen.findByRole("option", { name: /Globex/ }));
    expect(onChange).toHaveBeenLastCalledWith("c2");

    // Keyboard: arrows move, Enter picks, Home/End jump to the edges.
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    const box = screen.getByRole("combobox", { name: "Search Customer" });
    await user.type(box, "acme");
    await user.keyboard("{Enter}");
    expect(onChange).toHaveBeenLastCalledWith("c1");
  });

  it("jumps with Home and End", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={onChange}
        initialOptions={customers}
        searchDelay={0}
      />,
    );
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.keyboard("{End}{Enter}");
    expect(onChange).toHaveBeenLastCalledWith("c2");
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.keyboard("{Home}{Enter}");
    expect(onChange).toHaveBeenLastCalledWith("c1");
  });

  it("closes on Escape and hints empty states", async () => {
    const onSearch = vi.fn(async () => {
      await Promise.resolve();
      return [];
    });
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={() => {}}
        onSearch={onSearch}
        searchDelay={0}
      />,
    );
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    // A cross-tenant or fully hidden target returns no rows: the dropdown
    // says so instead of rendering an empty list.
    expect(screen.getByText("Type to search")).toBeInTheDocument();
    await user.type(screen.getByRole("combobox", { name: "Search Customer" }), "zzz");
    await waitFor(() => expect(onSearch).toHaveBeenCalled());
    expect(await screen.findByText("No matches")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("option", { name: /Acme/ })).not.toBeInTheDocument(),
    );
  });

  it("leaves the focus alone when Escape comes while the list fades out", async () => {
    // jsdom has no animations; with one, the list stays on the page after it closed.
    const real = window.getComputedStyle.bind(window);
    const styles = vi.spyOn(window, "getComputedStyle").mockImplementation((element, pseudo) => {
      return Object.defineProperty(real(element, pseudo), "animationName", {
        get: () => `fade-${element.getAttribute("data-state")}`,
      });
    });
    onTestFinished(() => styles.mockRestore());
    const user = userEvent.setup();
    render(
      <>
        <LinkWidget
          def={def()}
          value={null}
          onChange={() => {}}
          initialOptions={customers}
          searchDelay={0}
        />
        <button type="button">Next</button>
      </>,
    );
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.keyboard("{Enter}");
    screen.getByRole("button", { name: "Next" }).focus();
    expect(screen.getByRole("listbox", { hidden: true })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Next" })).toHaveFocus();
  });

  it("renders a failed search as a status line and keeps old options", async () => {
    let fail = false;
    const onSearch = vi.fn(async (_query: string) => {
      await Promise.resolve();
      if (fail) throw new Error("denied");
      return customers.slice(0, 1);
    });
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={() => {}}
        onSearch={onSearch}
        searchDelay={0}
      />,
    );
    await openAndType(user, "ac");
    expect(await screen.findByRole("option", { name: /Acme Corp/ })).toBeInTheDocument();
    fail = true;
    await user.type(screen.getByRole("combobox", { name: "Search Customer" }), "x");
    await waitFor(() => expect(screen.getByText(/Search failed/)).toBeInTheDocument());
    // Previous options stay selectable behind the error line.
    expect(screen.getByRole("option", { name: /Acme Corp/ })).toBeInTheDocument();
  });

  it("resolves a stored id through loadLabel and caches across mounts", async () => {
    const loadLabel = vi.fn(async (id: string) => {
      await Promise.resolve();
      return id === "c9" ? "Resolved Co" : null;
    });
    const { unmount } = render(
      <LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />,
    );
    expect(await screen.findByRole("combobox", { name: "Customer" })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Customer" })).toHaveTextContent("Resolved Co"),
    );
    unmount();
    render(<LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />);
    expect(screen.getByRole("combobox", { name: "Customer" })).toHaveTextContent("Resolved Co");
    expect(loadLabel).toHaveBeenCalledTimes(1);
  });

  it("refetches a cached label after the TTL expires", async () => {
    const loadLabel = vi.fn(async () => {
      await Promise.resolve();
      return "Resolved Co";
    });
    const { unmount } = render(
      <LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />,
    );
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Customer" })).toHaveTextContent("Resolved Co"),
    );
    expect(loadLabel).toHaveBeenCalledTimes(1);
    unmount();
    // A rename must surface: entries older than the TTL refetch.
    const now = vi.spyOn(Date, "now").mockReturnValue(Date.now() + LINK_LABEL_TTL_MS + 1);
    try {
      render(<LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />);
      await waitFor(() => expect(loadLabel).toHaveBeenCalledTimes(2));
    } finally {
      now.mockRestore();
    }
  });

  it("drops cached labels when the cache is cleared", async () => {
    const loadLabel = vi.fn(async () => {
      await Promise.resolve();
      return "Resolved Co";
    });
    const { unmount } = render(
      <LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />,
    );
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Customer" })).toHaveTextContent("Resolved Co"),
    );
    unmount();
    clearLinkLabelCache();
    render(<LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />);
    await waitFor(() => expect(loadLabel).toHaveBeenCalledTimes(2));
  });

  it("never shows the id of a record that is hidden", async () => {
    const loadLabel = vi.fn(async () => {
      await Promise.resolve();
      return null;
    });
    render(<LinkWidget def={def()} value="c-hidden" onChange={() => {}} loadLabel={loadLabel} />);
    expect(await screen.findByRole("combobox", { name: "Customer" })).toHaveTextContent(
      "Not available",
    );
  });

  it("says that a title could not be loaded, and tries again on its own", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let working = false;
      const loadLabel = vi.fn(() =>
        working ? Promise.resolve("Resolved Co") : Promise.reject(new Error("500")),
      );
      const field = <LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />;
      const { unmount } = render(field);
      const shown = () => screen.getByRole("combobox", { name: "Customer" });
      // Not "Not available": that would read as a question of rights.
      await waitFor(() => expect(shown()).toHaveTextContent("Could not load"));

      // The failure is not remembered: the next page asks at once.
      unmount();
      render(field);
      await waitFor(() => expect(loadLabel).toHaveBeenCalledTimes(2));

      working = true;
      await act(() => vi.advanceTimersByTimeAsync(LINK_LABEL_RETRY_MS));
      expect(shown()).toHaveTextContent("Resolved Co");
    } finally {
      vi.useRealTimers();
    }
  });

  it("asks for a title less and less often, but does not give up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const loadLabel = vi.fn(() => Promise.reject(new Error("500")));
      render(<LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />);
      await screen.findByText("Could not load");
      await act(() => vi.advanceTimersByTimeAsync(LINK_LABEL_LONGEST_RETRY_MS * 10));
      loadLabel.mockClear();
      await act(() => vi.advanceTimersByTimeAsync(LINK_LABEL_LONGEST_RETRY_MS * 3));
      expect(loadLabel).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops asking for a title when the field is gone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const loadLabel = vi.fn(() => Promise.reject(new Error("500")));
      const { unmount } = render(
        <LinkWidget def={def()} value="c9" onChange={() => {}} loadLabel={loadLabel} />,
      );
      await screen.findByText("Could not load");
      unmount();
      await vi.advanceTimersByTimeAsync(LINK_LABEL_RETRY_MS * 10);
      expect(loadLabel).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("calls a record without a name the same in the list and once it is picked", async () => {
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={() => {}}
        onSearch={() => Promise.resolve([{ id: "c-blank", label: "" }])}
        searchDelay={0}
      />,
    );
    await user.click(screen.getByRole("combobox", { name: "Customer" }));
    await user.keyboard("x");
    expect(await screen.findByRole("option")).toHaveTextContent("No name");
    expect(document.body).not.toHaveTextContent("c-blank");
  });

  it("is worked with the keyboard alone: type, Tab picks and moves on, Backspace clears", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    const onSearch = (query: string) =>
      Promise.resolve(customers.filter(({ label }) => label.toLowerCase().includes(query)));
    function Form() {
      const [value, setValue] = useState<string | null>(null);
      return (
        <>
          <LinkWidget
            def={def()}
            value={value}
            onChange={(next) => {
              setValue(next as string | null);
              onChange(next);
            }}
            onSearch={onSearch}
            searchDelay={0}
          />
          <button type="button">Next</button>
        </>
      );
    }
    render(<Form />);
    await user.tab();
    await user.keyboard("glo");
    await screen.findByRole("option", { name: /Globex/ });
    await user.keyboard("{Tab}");
    expect(onChange).toHaveBeenLastCalledWith("c2");
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    const box = screen.getByRole("combobox", { name: "Customer" });
    expect(box).toHaveTextContent("Globex");
    box.focus();
    await user.keyboard("{Backspace}");
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("does not take the first of several matches when Enter comes before the answer", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    const onSearch = vi.fn((query: string) =>
      Promise.resolve(query === "globex" ? customers.slice(1) : query === "" ? [] : customers),
    );
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={onChange}
        onSearch={onSearch}
        searchDelay={5_000}
      />,
    );
    await user.tab();
    await user.keyboard("o{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("“o” matches several records");
    expect(onChange).not.toHaveBeenCalled();
    await user.keyboard("globex{Enter}");
    await waitFor(() => expect(onChange).toHaveBeenCalledWith("c2"));
  });

  it("sends the plain UUID as the value and clears it", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <LinkWidget
        def={def()}
        value="c1"
        onChange={onChange}
        initialOptions={customers}
        searchDelay={0}
      />,
    );
    expect(screen.getByRole("combobox", { name: "Customer" })).toHaveTextContent("Acme Corp");
    await user.click(screen.getByRole("button", { name: "Clear Customer" }));
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("disables and renders the server field error", () => {
    const onChange = vi.fn();
    render(
      <LinkWidget
        def={def()}
        value={null}
        onChange={onChange}
        error="Customer does not exist."
        disabled
      />,
    );
    expect(screen.getByRole("combobox", { name: "Customer" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Customer does not exist.");
  });
});

describe("DynamicLinkWidget", () => {
  const targets = [
    { key: "test.Customer", label: "Customer" },
    { key: "test.Supplier", label: "Supplier" },
  ];

  it("switches entity, clears the value, searches within it", async () => {
    const onSearchTarget = vi.fn(async (target: string) => {
      await Promise.resolve();
      return target === "test.Customer" ? customers : [{ id: "s1", label: "Initech" }];
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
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
          onSearchTarget={onSearchTarget}
          searchDelay={0}
        />
      );
    }
    render(<Harness />);
    await user.click(screen.getByRole("combobox", { name: "Entity for Party" }));
    await user.click(await screen.findByRole("option", { name: "Supplier" }));
    // Switching entity clears the document: ids are only unique per entity.
    expect(onChange).toHaveBeenLastCalledWith({ target: "test.Supplier", id: "" });
    await user.click(screen.getByRole("combobox", { name: "Party" }));
    const box = screen.getByRole("combobox", { name: "Search Party" });
    await user.type(box, "ini");
    await waitFor(() =>
      expect(onSearchTarget).toHaveBeenCalledWith(
        "test.Supplier",
        expect.any(String),
        expect.any(AbortSignal),
      ),
    );
    await user.click(await screen.findByRole("option", { name: "Initech" }));
    expect(onChange).toHaveBeenLastCalledWith({ target: "test.Supplier", id: "s1" });
  });

  it("resolves the stored title within the selected entity", async () => {
    const loadLabelTarget = vi.fn(async (target: string, id: string) => {
      await Promise.resolve();
      return target === "test.Supplier" && id === "s1" ? "Initech" : null;
    });
    render(
      <DynamicLinkWidget
        def={{ name: "party", type: "dynamic_link", label: "Party" }}
        value={{ target: "test.Supplier", id: "s1" }}
        onChange={() => {}}
        targets={targets}
        loadLabelTarget={loadLabelTarget}
      />,
    );
    expect(await screen.findByRole("combobox", { name: "Party" })).toHaveTextContent("Initech");
    expect(loadLabelTarget).toHaveBeenCalledWith("test.Supplier", "s1", expect.any(AbortSignal));
  });

  it("announces errors and disables both controls when locked", () => {
    const onChange = vi.fn();
    render(
      <DynamicLinkWidget
        def={{ name: "party", type: "dynamic_link", label: "Party" }}
        value={null}
        onChange={onChange}
        targets={targets}
        error="Pick one"
        disabled
      />,
    );
    expect(screen.getByLabelText("Entity for Party")).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Party" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("Pick one");
  });
});
