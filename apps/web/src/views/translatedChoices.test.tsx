import type { CompiledView, Document, EntityMeta, FieldDef } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw";
import { describe, expect, it, vi } from "vitest";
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

/** The customer board, with other fields on its cards. */
function boardWith(cardFields: string[] = ["email"]): CompiledView {
  const layout = customerKanbanView.layout.map((node) =>
    "kanban" in node ? { kanban: { ...node.kanban, card_fields: cardFields } } : node,
  );
  return { ...customerKanbanView, layout };
}

interface Screens {
  meta?: EntityMeta;
  listView?: CompiledView;
  cardFields?: string[];
}

function useBackend(
  records: Document[] = customerRecords,
  screens: Screens = { listView: customerListView },
): { queries: string[]; sent: unknown[] } {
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
      meta: screens.meta ?? hungarianMeta,
      formView: customerFormView,
      listView: screens.listView,
      kanbanView: boardWith(screens.cardFields),
      records,
    }),
  );
  return seen;
}

/** Run `body` as if the screen were a phone's. */
async function onPhone(body: () => Promise<void>): Promise<void> {
  vi.stubGlobal("matchMedia", (media: string) =>
    Object.assign(new EventTarget(), { matches: true, media }),
  );
  try {
    await body();
  } finally {
    vi.unstubAllGlobals();
  }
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

  it("shows every label of a multi-select", async () => {
    const tags: FieldDef = {
      name: "tags",
      type: "multi_select",
      label: "Tags",
      in_list_view: true,
      options: {
        choices: [{ value: "vip", label: "Kiemelt" }, { value: "new", label: "Új" }, "eu"],
      },
    };
    useBackend([{ ...customerRecords[0], tags: ["vip", "new", "eu"] }], {
      meta: { ...hungarianMeta, fields: [...hungarianMeta.fields, tags] },
      listView: undefined,
    });
    renderWithProviders(<ListView entity={ENTITY} />);
    expect(await screen.findByText("Kiemelt, Új, eu")).toBeInTheDocument();
  });

  it("shows labels on the cards of a phone", async () => {
    await onPhone(async () => {
      useBackend();
      renderWithProviders(<ListView entity={ENTITY} />);
      const card = await screen.findByRole("link", { name: /Acme/ });
      expect(card).toHaveTextContent("Élő"); // the badge
      expect(card).not.toHaveTextContent("Active");
    });
  });

  it("shows the labels of a second select and a multi-select in the detail lines of a phone card", async () => {
    const segment: FieldDef = {
      name: "segment",
      type: "select",
      label: "Segment",
      in_list_view: true,
      options: { choices: [{ value: "Retail", label: "Kiskereskedelem" }] },
    };
    const tags: FieldDef = {
      name: "tags",
      type: "multi_select",
      label: "Tags",
      in_list_view: true,
      options: { choices: [{ value: "vip", label: "Kiemelt" }, "eu"] },
    };
    const [name, ...others] = hungarianMeta.fields.filter((field) => field.name !== "email");
    if (name === undefined) throw new Error("the fixture has no fields");
    const status = others.filter((field) => field.name === "status");
    await onPhone(async () => {
      useBackend([{ ...customerRecords[0], segment: "Retail", tags: ["vip", "eu"] }], {
        meta: { ...hungarianMeta, fields: [name, ...status, segment, tags] },
        listView: undefined,
      });
      renderWithProviders(<ListView entity={ENTITY} />);
      const card = await screen.findByRole("link", { name: /Acme/ });
      expect(card).toHaveTextContent("Kiskereskedelem");
      expect(card).toHaveTextContent("Kiemelt, eu");
    });
  });

  it("shows labels in the fields and badges of board cards", async () => {
    useBackend(customerRecords, { cardFields: ["status"] });
    renderWithProviders(<KanbanView entity={ENTITY} />);
    const card = await screen.findByTestId("kanban-card-rec-1");
    // Once as a card field, once as a badge.
    expect(within(card).getAllByText("Élő")).toHaveLength(2);
    expect(within(card).queryByText("Active")).not.toBeInTheDocument();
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
