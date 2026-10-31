import { http, HttpResponse } from "msw";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { server } from "../test/msw/server.js";
import { fakeBackend } from "../test/msw/handlers.js";
import {
  customerKanbanView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { renderWithProviders } from "../test/render.js";
import { KanbanView } from "./KanbanView.js";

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

const ENTITY = "test.Customer";

function useBackend(records = customerRecords) {
  server.use(
    ...fakeBackend(ENTITY, {
      meta: customerMeta,
      listView: customerListView,
      kanbanView: customerKanbanView,
      records,
    }),
  );
}

describe("<KanbanView>", () => {
  it("renders one column per choice with cards grouped by status", async () => {
    useBackend();
    renderWithProviders(<KanbanView entity={ENTITY} />);

    for (const column of ["Lead", "Active", "Inactive"]) {
      expect(await screen.findByRole("heading", { name: column })).toBeInTheDocument();
    }
    const active = screen.getByRole("region", { name: /Active/ });
    expect(within(active).getByText("Acme")).toBeInTheDocument();
    const lead = screen.getByRole("region", { name: /Lead/ });
    expect(within(lead).getByText("Globex")).toBeInTheDocument();
  });

  it("moves a card through the keyboard Move-to menu", async () => {
    useBackend();
    const user = userEvent.setup();
    renderWithProviders(<KanbanView entity={ENTITY} />);
    await screen.findByText("Globex");

    await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
    await user.click(screen.getByRole("menuitem", { name: "Move to Active" }));

    await waitFor(() => {
      const active = screen.getByRole("region", { name: /Active/ });
      expect(within(active).getByText("Globex")).toBeInTheDocument();
    });
  });

  it("shows the conflict banner and reverts when the version changed", async () => {
    useBackend();
    server.use(
      http.patch(`/api/v1/resource/${ENTITY}/:id`, () =>
        HttpResponse.json(
          { title: "modified concurrently", details: { current_version: 9 } },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<KanbanView entity={ENTITY} />);
    await screen.findByText("Globex");

    await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
    await user.click(screen.getByRole("menuitem", { name: "Move to Active" }));

    expect(await screen.findByText("This record was changed by someone else.")).toBeInTheDocument();
    // The card reverts to its original column.
    await waitFor(() => {
      const lead = screen.getByRole("region", { name: /Lead/ });
      expect(within(lead).getByText("Globex")).toBeInTheDocument();
    });
  });

  it("shows an alert when the board is misconfigured", async () => {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: customerMeta,
        listView: customerListView,
        records: customerRecords,
      }),
    );
    renderWithProviders(<KanbanView entity={ENTITY} />);

    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
