import type { Document, EntityMeta } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import {
  customerFormView,
  customerKanbanView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";
import { KanbanView } from "./KanbanView.js";
import { ListView } from "./ListView.js";

/*
 * A select stores a value and shows a label. The API sends both when the
 * user's language calls the value something else; whatever the user picks, the
 * value is what goes back.
 */

const ENTITY = "test.Customer";
const LABELS: Record<string, string> = {
  Lead: "Érdeklődő",
  Active: "Élő",
  Inactive: "Megszűnt",
};

const hungarianMeta: EntityMeta = {
  ...customerMeta,
  fields: customerMeta.fields.map((field) =>
    field.name === "status"
      ? {
          ...field,
          options: {
            ...field.options,
            choices: Object.entries(LABELS).map(([value, label]) => ({ value, label })),
          },
        }
      : field,
  ),
};

function useBackend(records: Document[] = customerRecords): { queries: string[]; sent: unknown[] } {
  const seen = { queries: [] as string[], sent: [] as unknown[] };
  server.use(
    http.all(`/api/v1/resource/${ENTITY}`, async ({ request }) => {
      if (request.method === "GET") seen.queries.push(new URL(request.url).search);
      else seen.sent.push(await request.clone().json());
    }),
    http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ request }) => {
      seen.sent.push(await request.clone().json());
    }),
    ...fakeBackend(ENTITY, {
      meta: hungarianMeta,
      formView: customerFormView,
      listView: customerListView,
      kanbanView: customerKanbanView,
      records,
    }),
  );
  return seen;
}

describe("selects whose labels differ from their values", () => {
  it("shows labels in list rows and filters by the value", async () => {
    const seen = useBackend();
    const user = userEvent.setup();
    renderWithProviders(<ListView entity={ENTITY} />);

    const row = (await screen.findByText("Acme")).closest("tr");
    expect(row).toHaveTextContent("Élő");
    expect(row).not.toHaveTextContent("Active");

    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Élő" }));

    await waitFor(() => expect(screen.queryByText("Globex")).not.toBeInTheDocument());
    expect(screen.getByText("Acme")).toBeInTheDocument();
    expect(decodeURIComponent(seen.queries.at(-1) ?? "")).toContain('"value":"Active"');
  });

  it("names board columns by label and moves cards by value", async () => {
    const seen = useBackend();
    const user = userEvent.setup();
    renderWithProviders(<KanbanView entity={ENTITY} />);

    for (const label of Object.values(LABELS)) {
      expect(await screen.findByRole("heading", { name: label })).toBeInTheDocument();
    }
    await screen.findByText("Globex");
    await user.click(screen.getByRole("button", { name: "Move Globex to another column" }));
    await user.click(screen.getByRole("menuitem", { name: "Move to Élő" }));

    await waitFor(() => {
      const active = screen.getByRole("region", { name: /Élő/ });
      expect(within(active).getByText("Globex")).toBeInTheDocument();
    });
    expect(seen.sent).toEqual([expect.objectContaining({ status: "Active" })]);
  });

  it("shows the stored value of a record and saves the value picked", async () => {
    const seen = useBackend();
    const user = userEvent.setup();
    renderWithProviders(<FormView entity={ENTITY} documentId="rec-1" />);

    const status = await screen.findByRole("combobox", { name: /Status/ });
    await waitFor(() => expect(status).toHaveTextContent("Élő"));
    expect(screen.getByTitle("Status: Élő")).toHaveTextContent("Élő");

    await user.click(status);
    await user.click(await screen.findByRole("option", { name: "Megszűnt" }));
    await user.click(screen.getByRole("button", { name: /Save/ }));

    await waitFor(() => expect(seen.sent).toHaveLength(1));
    expect(seen.sent[0]).toMatchObject({ status: "Inactive" });
  });
});
