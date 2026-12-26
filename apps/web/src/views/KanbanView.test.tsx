import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import {
  customerKanbanView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { KanbanView } from "./KanbanView.js";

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

  it("groups by the workflow state, which no field lists, and moves nothing", async () => {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: {
          ...customerMeta,
          workflow: {
            workflow: "Approval",
            entity: ENTITY,
            state_field: "workflow_state",
            initial_state: "Draft",
            states: [
              { name: "Draft", docstatus: 0 },
              { name: "Approved", docstatus: 1 },
              { name: "On Hold", docstatus: 1 },
            ],
            transitions: [],
          },
        },
        listView: customerListView,
        kanbanView: {
          ...customerKanbanView,
          layout: [
            {
              kanban: {
                id: "kb",
                group_by: "workflow_state",
                title_field: "customer_name",
                column_order: ["Approved", "Draft"],
              },
            },
          ],
        },
        records: customerRecords.map((record, index) => ({
          ...record,
          workflow_state: index === 0 ? "Approved" : "Draft",
        })),
      }),
    );
    renderWithProviders(<KanbanView entity={ENTITY} />);

    const approved = await screen.findByRole("region", { name: /Approved/ });
    expect(await within(approved).findByText("Acme")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const headings = screen.getAllByRole("heading", { level: 2 }).map((node) => node.textContent);
    expect(headings.slice(0, 3)).toEqual(["Approved", "Draft", "On Hold"]);
    expect(screen.queryByRole("button", { name: /to another column/ })).not.toBeInTheDocument();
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
