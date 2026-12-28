import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import {
  approvalKanbanView,
  approvalMeta,
  approvalRecords,
  customerKanbanView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import {
  ITEM,
  itemMeta,
  itemRecords,
  ORDER,
  orderMeta,
  orderRecords,
} from "../test/orderFixtures.js";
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

  it("blames nobody for a move that collided with another write", async () => {
    useBackend();
    server.use(
      http.patch(`/api/v1/resource/${ENTITY}/:id`, () =>
        HttpResponse.json({ title: "x", details: { retryable: true } }, { status: 409 }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<KanbanView entity={ENTITY} />);
    await screen.findByText("Globex");
    await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
    await user.click(screen.getByRole("menuitem", { name: "Move to Active" }));

    expect(await screen.findByText(/the card is back where it was/)).toBeInTheDocument();
    expect(screen.queryByText(/changed by someone else/)).not.toBeInTheDocument();
  });

  it.each(["lost", "cut"])(
    "says that it is not known whether a card moved, shows where it is, and goes on (%s)",
    async (how) => {
      useBackend(customerRecords.map((record) => ({ ...record })));
      let requests = 0;
      server.use(
        http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ request }) => {
          requests += 1;
          if (requests > 1) return undefined;
          // The backend carries it out, but its answer does not arrive.
          await fetch(request.url, { method: "PATCH", body: await request.text() });
          return how === "lost" ? HttpResponse.error() : new HttpResponse('{"id":');
        }),
      );
      const user = userEvent.setup();
      renderWithProviders(<KanbanView entity={ENTITY} />);
      await screen.findByText("Globex");
      await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
      await user.click(screen.getByRole("menuitem", { name: "Move to Active" }));

      expect(await screen.findByText(/not known whether the card was moved/)).toBeInTheDocument();
      expect(screen.queryByText(/back where it was/)).not.toBeInTheDocument();
      expect(screen.queryByText(/changed by someone else/)).not.toBeInTheDocument();
      await waitFor(() => {
        const active = screen.getByRole("region", { name: /Active/ });
        expect(within(active).getByText("Globex")).toBeInTheDocument();
      });

      await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
      await user.click(screen.getByRole("menuitem", { name: "Move to Inactive" }));
      await waitFor(() => {
        const inactive = screen.getByRole("region", { name: /Inactive/ });
        expect(within(inactive).getByText("Globex")).toBeInTheDocument();
      });
      expect(screen.queryByText(/changed by someone else/)).not.toBeInTheDocument();
    },
  );

  it("counts a move as done when its answer is no longer kept", async () => {
    // The lists don't show the move yet, so the card is moved the same way again.
    useBackend();
    let requests = 0;
    const [globex] = customerRecords.filter((record) => record.customer_name === "Globex");
    server.use(
      http.patch(`/api/v1/resource/${ENTITY}/:id`, ({ params }) => {
        requests += 1;
        if (requests === 1) return HttpResponse.error();
        const details = { records: [{ entity: ENTITY, id: params.id }] };
        return HttpResponse.json({ title: "Already done", details }, { status: 410 });
      }),
      http.get(`/api/v1/resource/${ENTITY}/${String(globex?.id)}`, () =>
        HttpResponse.json({ ...globex, status: "Active", version: 9 }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<KanbanView entity={ENTITY} />);
    await screen.findByText("Globex");
    for (const heard of [/not known whether the card was moved/, /^Moved Globex to Active/]) {
      await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
      await user.click(screen.getByRole("menuitem", { name: "Move to Active" }));
      expect(await screen.findByText(heard)).toBeInTheDocument();
    }
    expect(requests).toBe(2);
    expect(screen.queryByText(/changed by someone else/)).not.toBeInTheDocument();
  });

  it("knows its own move when the board was loaded again before the move arrived", async () => {
    const records = customerRecords.map((record) => ({ ...record }));
    // The lists don't show the moves yet.
    useBackend();
    const answers = new Map<string | null, { sent: string; answer: object }>();
    server.use(
      http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ request, params }) => {
        const key = request.headers.get("Idempotency-Key");
        const sent = await request.text();
        const before = answers.get(key);
        if (before !== undefined) {
          const errors = [{ field: "Idempotency-Key", message: "used" }];
          if (before.sent !== sent) return HttpResponse.json({ errors }, { status: 422 });
          return HttpResponse.json(before.answer);
        }
        const { version, ...values } = JSON.parse(sent) as { version: number };
        const row = records.find((record) => record.id === params.id);
        if (row?.version !== version) return HttpResponse.json({ title: "x" }, { status: 409 });
        Object.assign(row, values, { version: version + 1 });
        answers.set(key, { sent, answer: { ...row } });
        return answers.size === 1 ? HttpResponse.error() : HttpResponse.json(row);
      }),
    );
    const user = userEvent.setup();
    renderWithProviders(<KanbanView entity={ENTITY} />);
    await screen.findByText("Globex");
    const moveTo = async (column: string) => {
      await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
      await user.click(screen.getByRole("menuitem", { name: `Move to ${column}` }));
    };
    await moveTo("Active");
    expect(await screen.findByText(/not known whether the card was moved/)).toBeInTheDocument();
    await moveTo("Inactive");
    await waitFor(() => expect(answers.size).toBe(2));
    expect(await screen.findByText("Moved Globex to Inactive.")).toBeInTheDocument();
    expect(screen.queryByText(/changed by someone else/)).not.toBeInTheDocument();
    expect(records.find((record) => record.customer_name === "Globex")).toMatchObject({
      status: "Inactive",
    });
  });

  it("groups by the workflow state, which no field lists, and moves nothing", async () => {
    server.use(
      ...fakeBackend(ENTITY, {
        meta: approvalMeta,
        listView: customerListView,
        kanbanView: approvalKanbanView,
        records: approvalRecords,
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

  it("names the columns of a workflow in the user's language", async () => {
    const workflow = approvalMeta.workflow!;
    const states = workflow.states.map((state) => ({ ...state, label: `${state.name} (hu)` }));
    server.use(
      ...fakeBackend(ENTITY, {
        meta: { ...approvalMeta, workflow: { ...workflow, states } },
        listView: customerListView,
        kanbanView: approvalKanbanView,
        records: approvalRecords,
      }),
    );
    renderWithProviders(<KanbanView entity={ENTITY} />);

    const approved = await screen.findByRole("region", { name: /^Approved \(hu\)/ });
    // Found by the name, which is what the records store.
    expect(await within(approved).findByText("Acme")).toBeInTheDocument();
    expect(within(approved).getByRole("heading", { level: 2 })).toHaveTextContent("Approved (hu)");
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

  it("shows what a card links to by its title, with one request per column", async () => {
    const requests: string[] = [];
    server.use(
      http.get(`/api/v1/resource/${ITEM}`, ({ request }) => {
        requests.push(new URL(request.url).searchParams.get("filters") ?? "");
        return HttpResponse.json({ items: itemRecords.slice(0, 1), next_cursor: null });
      }),
      ...fakeBackend(ITEM, { meta: itemMeta, records: [] }),
      ...fakeBackend(ORDER, {
        meta: orderMeta,
        records: orderRecords.map((record) => ({ ...record, status: "Draft" })),
        kanbanView: {
          key: `${ORDER}.kanban`,
          view_type: "kanban",
          layout: [{ kanban: { id: "board", group_by: "status", card_fields: ["main_item"] } }],
        },
      }),
    );
    renderWithProviders(<KanbanView entity={ORDER} />);

    expect(await screen.findByText(/Bolt M8/)).toBeInTheDocument();
    expect(screen.getByText(/Not available/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("item-");
    expect(requests).toEqual([
      JSON.stringify({ field: "id", op: "in", value: ["item-bolt", "item-nut"] }),
    ]);
  });
});
