import {
  FrontendRegistry,
  setTimeZone,
  type CompiledView,
  type EntityMeta,
  type RowActionSlotProps,
} from "@justerp/engine";
import importExportModule from "@justerp/module-import-export";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { customerListView, customerMeta, customerRecords } from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { ListView } from "./ListView.js";

const ENTITY = "test.Customer";

function useBackend(records = customerRecords) {
  server.use(...fakeBackend(ENTITY, { meta: customerMeta, listView: customerListView, records }));
}

describe("<ListView>", () => {
  it("renders rows from the list layout with plain-text cells", async () => {
    useBackend();
    renderWithProviders(<ListView entity={ENTITY} />);

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.getByText("globex@example.com")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Customer" })).toBeInTheDocument();
  });

  it("captions rows with the naming-series name, never the UUID", async () => {
    useBackend();
    renderWithProviders(<ListView entity={ENTITY} />);

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.getByText("CUST-00001")).toBeInTheDocument();
    expect(screen.getByText("CUST-00002")).toBeInTheDocument();
    expect(screen.queryByText("rec-1")).toBeNull();
    expect(screen.queryByText("rec-2")).toBeNull();
  });

  it("shows an empty state with a New action when no records exist", async () => {
    useBackend([]);
    renderWithProviders(<ListView entity={ENTITY} />);

    expect(await screen.findByText("No Customer records found.")).toBeInTheDocument();
    // Header action plus the in-place empty-state action.
    expect(screen.getAllByRole("button", { name: "New" })).toHaveLength(2);
  });

  it("shows an error with retry when the list fails", async () => {
    useBackend();
    server.use(
      http.get(`/api/v1/resource/${ENTITY}`, () => HttpResponse.json({}, { status: 500 })),
    );
    renderWithProviders(<ListView entity={ENTITY} />);

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("filters by a text field with a contains search", async () => {
    useBackend();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ENTITY} />);
    await screen.findByText("Acme");

    await user.type(screen.getByPlaceholderText("Search Customer name"), "Glob");

    await waitFor(() => {
      expect(screen.queryByText("Acme")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Globex")).toBeInTheDocument();
  });

  it("filters by a select field with an exact match", async () => {
    useBackend();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ENTITY} />);
    await screen.findByText("Acme");

    // shadcn Select is a button + listbox, not a native select.
    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Active" }));

    await waitFor(() => {
      expect(screen.queryByText("Globex")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Acme")).toBeInTheDocument();
  });

  it("sorts through order_by when a sortable header is clicked", async () => {
    useBackend();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ENTITY} />);
    await screen.findByText("Acme");

    await user.click(screen.getByRole("button", { name: /Customer name/ }));

    await waitFor(() => {
      const rows = screen.getAllByRole("row");
      // Header row plus two records, ascending: Acme first.
      expect(rows).toHaveLength(3);
      expect(rows[1]).toHaveTextContent("Acme");
    });
  });

  it("renders the server forbidden message instead of a blank page", async () => {
    useBackend();
    server.use(
      http.get(`/api/v1/resource/${ENTITY}`, () =>
        HttpResponse.json(
          { type: "forbidden", title: "test.Customer: 'list' not allowed for role viewer" },
          { status: 403 },
        ),
      ),
    );
    renderWithProviders(<ListView entity={ENTITY} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load records.");
    expect(alert).toHaveTextContent("test.Customer: 'list' not allowed for role viewer");
  });

  it("falls back to in_list_view fields without a list layout", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    renderWithProviders(<ListView entity={ENTITY} />);

    // Phone is not in_list_view, so it must not render as a column.
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.queryByText("555-0100")).not.toBeInTheDocument();
  });

  it("shows a bulk bar for selected rows and clears it", async () => {
    useBackend();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ENTITY} />);
    await screen.findByText("Acme");

    expect(screen.queryByText("2 selected")).not.toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select all rows" }));
    expect(await screen.findByText("2 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByText("2 selected")).not.toBeInTheDocument();
  });

  it("renders record cards instead of the table on small screens", async () => {
    useBackend();
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = (query: string) => ({
      matches: true,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      // eslint-disable-next-line @typescript-eslint/no-deprecated -- the matchMedia stub implements the legacy listener API that some libraries still call
      addListener: () => undefined,
      // eslint-disable-next-line @typescript-eslint/no-deprecated -- the matchMedia stub implements the legacy listener API that some libraries still call
      removeListener: () => undefined,
      onchange: null,
      dispatchEvent: () => false,
    });
    try {
      renderWithProviders(<ListView entity={ENTITY} />);
      expect(await screen.findByText("Acme")).toBeInTheDocument();
      expect(screen.queryByRole("table")).not.toBeInTheDocument();
      expect(screen.getByRole("link", { name: /Acme/ })).toHaveAttribute(
        "href",
        "/app/test.Customer/rec-1",
      );
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });
});

describe("<ListView> tree filters (issue #263)", () => {
  const TREE = "test.Node";
  const nodeMeta: EntityMeta = {
    key: TREE,
    module: "test",
    table: "test.node",
    label: "Node",
    title_field: "title",
    search_fields: ["title"],
    metadata_version: 1,
    fields: [
      { name: "title", type: "data", label: "Title", in_list_view: true, in_filter: true },
      { name: "parent", type: "link", label: "Parent", target: TREE },
    ],
    tree: { parent: "parent", max_depth: 32 },
    views: {},
  };
  const nodeListView: CompiledView = {
    key: "test.Node.list",
    view_type: "list",
    layout: [
      {
        table: { id: "tbl_nodes" },
        children: [{ column: { id: "c_title", field: "title" } }],
      },
    ],
  };
  const nodeRecords: Record<string, unknown>[] = [
    { id: "n-root", name: "N-ROOT", title: "root", parent: null },
    { id: "n-a", name: "N-A", title: "alpha", parent: "n-root" },
    { id: "n-g", name: "N-G", title: "gamma", parent: "n-a" },
  ];

  function useTreeBackend() {
    server.use(
      ...fakeBackend(TREE, { meta: nodeMeta, listView: nodeListView, records: nodeRecords }),
    );
  }

  it("offers descendant_of for tree entities and filters the subtree", async () => {
    useTreeBackend();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={TREE} />);
    await screen.findByText("root");

    const subtree = screen.getByLabelText("Descendant of");
    expect(subtree).toHaveAttribute("placeholder", "Ancestor name or ID");
    await user.type(subtree, "N-A");

    await waitFor(() => {
      expect(screen.queryByText("root")).not.toBeInTheDocument();
    });
    expect(screen.queryByText("alpha")).not.toBeInTheDocument();
    expect(screen.getByText("gamma")).toBeInTheDocument();
  });

  it("includes the ancestor itself when checked", async () => {
    useTreeBackend();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={TREE} />);
    await screen.findByText("root");

    await user.type(screen.getByLabelText("Descendant of"), "N-A");
    await user.click(screen.getByRole("checkbox", { name: "Include the ancestor itself" }));

    await waitFor(() => {
      expect(screen.queryByText("root")).not.toBeInTheDocument();
    });
    expect(screen.getByText("alpha")).toBeInTheDocument();
    expect(screen.getByText("gamma")).toBeInTheDocument();
  });

  it("hides the subtree filter for non-tree entities", async () => {
    useBackend();
    renderWithProviders(<ListView entity={ENTITY} />);
    await screen.findByText("Acme");

    expect(screen.queryByLabelText("Descendant of")).toBeNull();
  });
});

describe("<ListView> filter on a day (issue #538)", () => {
  afterEach(() => setTimeZone(null));

  it("filters a date by the day, and a point in time by the day of the person", async () => {
    const fields = [
      ...customerMeta.fields,
      { name: "due", type: "date" as const, label: "Due", in_filter: true },
      { name: "met_at", type: "datetime" as const, label: "Met", in_filter: true },
    ];
    server.use(
      ...fakeBackend(ENTITY, { meta: { ...customerMeta, fields }, listView: customerListView }),
    );
    const sent: unknown[] = [];
    server.events.on("request:start", ({ request }) => {
      const filters = new URL(request.url).searchParams.get("filters");
      if (filters !== null) sent.push(JSON.parse(filters));
    });
    setTimeZone("Europe/Budapest");
    renderWithProviders(<ListView entity={ENTITY} />);

    fireEvent.change(await screen.findByLabelText("Due"), { target: { value: "2026-10-25" } });
    await waitFor(() =>
      expect(sent.at(-1)).toEqual({ field: "due", op: "=", value: "2026-10-25" }),
    );
    fireEvent.change(screen.getByLabelText("Due"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Met"), { target: { value: "2026-10-25" } });
    // This day has 25 hours.
    const met = (from: string, to: string) => ({
      and: [
        { field: "met_at", op: ">=", value: from },
        { field: "met_at", op: "<", value: to },
      ],
    });
    await waitFor(() =>
      expect(sent.at(-1)).toEqual(met("2026-10-24T22:00:00+00:00", "2026-10-25T23:00:00+00:00")),
    );
    act(() => setTimeZone("Asia/Kolkata"));
    await waitFor(() =>
      expect(sent.at(-1)).toEqual(met("2026-10-24T18:30:00+00:00", "2026-10-25T18:30:00+00:00")),
    );
  });
});

describe("<ListView> filter on an id (issue #501)", () => {
  const id = "01a2b3f6-aacb-72ea-8a06-b47ec7c62c57";

  function useSourceIds(): void {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: {
          ...customerMeta,
          fields: [
            ...customerMeta.fields,
            { name: "source_id", type: "data", label: "Source", in_filter: true, holds_id: true },
          ],
        },
        listView: customerListView,
        records: customerRecords.map((record, index) => ({
          ...record,
          source_id: index === 0 ? id : `${id}-longer`,
        })),
      }),
    );
  }

  it("asks for the whole id and filters by none until then", async () => {
    useSourceIds();
    const sent: string[] = [];
    server.events.on("request:start", ({ request }) => {
      const filters = new URL(request.url).searchParams.get("filters");
      if (filters !== null) sent.push(filters);
    });
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ENTITY} />);
    await screen.findByText("Acme");
    const input = screen.getByLabelText("Source");
    expect(input).not.toHaveAccessibleDescription();

    await user.type(input, id.slice(0, -1));

    expect(input).toHaveAccessibleDescription("Enter the whole ID to filter.");
    expect(screen.getByText("globex@example.com")).toBeInTheDocument();
    expect(sent).toEqual([]);

    await user.type(input, id.slice(-1));

    await waitFor(() => {
      expect(screen.queryByText("globex@example.com")).not.toBeInTheDocument();
    });
    expect(input).not.toHaveAccessibleDescription();
    expect(sent.map((filters): unknown => JSON.parse(filters))).toEqual([
      { field: "source_id", op: "=", value: id },
    ]);
  });

  it("finds the exact id instead of a part of it", async () => {
    useSourceIds();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ENTITY} />);
    await screen.findByText("Acme");
    const rows = screen.getAllByRole("row").length;

    await user.type(screen.getByLabelText("Source"), id);

    // The heading and the one record.
    await waitFor(() => {
      expect(screen.getAllByRole("row")).toHaveLength(2);
    });
    expect(rows).toBeGreaterThan(2);
  });
});

describe("<ListView> list toolbar slot (issue #223)", () => {
  it("shows no Import or Export without a contributing module", async () => {
    useBackend();
    const registry = new FrontendRegistry();
    renderWithProviders(<ListView entity={ENTITY} registry={registry} />);

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    // The toolbar itself is intact: tenant actions still render.
    expect(screen.getByRole("button", { name: "New" })).toBeInTheDocument();
  });

  it("shows Import and Export with the import_export module enabled", async () => {
    useBackend();
    const registry = new FrontendRegistry();
    registry.registerModule(importExportModule);
    renderWithProviders(<ListView entity={ENTITY} registry={registry} />);

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export" })).toBeInTheDocument();
  });

  it("passes on what the server lets the caller do with the records (issue #492)", async () => {
    useBackend();
    server.use(
      http.get(`/api/v1/meta/${ENTITY}`, () =>
        HttpResponse.json({
          ...customerMeta,
          caller_rights: { create: true, import: false, export: false },
        }),
      ),
    );
    const registry = new FrontendRegistry();
    registry.registerModule(importExportModule);
    renderWithProviders(<ListView entity={ENTITY} registry={registry} />);

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
  });
});

describe("<ListView> actions for the selected rows (issue #490)", () => {
  function withRowAction(component: (props: RowActionSlotProps) => React.JSX.Element) {
    const registry = new FrontendRegistry();
    registry.registerModule({
      name: "stamps",
      slots: { "{entity}.list.row_actions": component },
    });
    return registry;
  }

  it("shows them with the selection, and says which rows are selected", async () => {
    useBackend();
    const user = userEvent.setup();
    const registry = withRowAction(({ entity, documentIds = [] }) => (
      <button type="button">{`Stamp ${entity} ${documentIds.join(" ")}`}</button>
    ));
    renderWithProviders(<ListView entity={ENTITY} registry={registry} />);
    await screen.findByText("Acme");
    expect(screen.queryByRole("button", { name: /Stamp/ })).toBeNull();

    await user.click(screen.getByRole("checkbox", { name: "Select all rows" }));
    expect(
      await screen.findByRole("button", { name: `Stamp ${ENTITY} rec-1 rec-2` }),
    ).toBeInTheDocument();
    // Only the selected rows, not all of the page.
    const [, first] = screen.getAllByRole("checkbox");
    if (first === undefined) throw new Error("no row to clear");
    await user.click(first);
    expect(screen.getByRole("button", { name: `Stamp ${ENTITY} rec-2` })).toBeInTheDocument();
    await user.click(first);
    // Only the number is read out, not the buttons beside it.
    expect(screen.getByText("2 selected")).toHaveAttribute("role", "status");

    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByRole("button", { name: /Stamp/ })).toBeNull();
  });

  it("keeps the list when one of them breaks", async () => {
    useBackend();
    const silenced = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const user = userEvent.setup();
    const registry = withRowAction(() => {
      throw new Error("broken stamp");
    });
    renderWithProviders(<ListView entity={ENTITY} registry={registry} />);
    await screen.findByText("Acme");
    await user.click(screen.getByRole("checkbox", { name: "Select all rows" }));
    expect(await screen.findByText("2 selected")).toBeInTheDocument();
    expect(screen.getByText("Acme")).toBeInTheDocument();
    silenced.mockRestore();
  });
});
