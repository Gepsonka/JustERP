import { http, HttpResponse } from "msw";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { customerListView, customerMeta, customerRecords } from "../test/fixtures.js";
import { renderWithProviders } from "../test/render.js";
import { ListView } from "./ListView.js";

// Views subscribe to realtime hints; stub the channel surface so view tests
// stay on the unit side (the hook itself is covered in engine/realtime.test).
vi.mock("../app/supabaseClient.js", () => {
  function stubChannel() {
    const channel = {
      on: () => channel,
      subscribe: () => channel,
      unsubscribe: () => undefined,
    };
    return channel;
  }
  return { getSupabase: () => ({ channel: () => stubChannel() }) };
});

const ENTITY = "crm.Customer";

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

    await user.selectOptions(screen.getByLabelText("Status"), "Active");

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
          { type: "forbidden", title: "crm.Customer: 'list' not allowed for role viewer" },
          { status: 403 },
        ),
      ),
    );
    renderWithProviders(<ListView entity={ENTITY} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load records.");
    expect(alert).toHaveTextContent("crm.Customer: 'list' not allowed for role viewer");
  });

  it("falls back to in_list_view fields without a list layout", async () => {
    server.use(...fakeBackend(ENTITY, { meta: customerMeta, records: customerRecords }));
    renderWithProviders(<ListView entity={ENTITY} />);

    // Phone is not in_list_view, so it must not render as a column.
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.queryByText("555-0100")).not.toBeInTheDocument();
  });
});
