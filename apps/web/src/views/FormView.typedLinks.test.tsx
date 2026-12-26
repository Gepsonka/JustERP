/** A name typed into a link field is never left out of what is saved (#414). */
import {
  hasUnsavedChanges,
  useSessionStore,
  type CompiledView,
  type EntityMeta,
  type LayoutNode,
  type WorkflowDefinition,
} from "@justerp/engine";
import { notifyManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { http, HttpResponse, type RequestHandler } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import {
  ITEM,
  itemMeta,
  itemRecords,
  ORDER,
  orderFormView,
  orderMeta,
  orderRecords,
} from "../test/orderFixtures.js";
import { renderWithProviders, testQueryClient } from "../test/render.js";
import { FormView } from "./FormView.js";

type Doc = Record<string, unknown>;

const PATH = `/api/v1/resource/${ORDER}/order-1`;
const LINES = orderRecords[0]?.lines as Doc[];
const workflow: WorkflowDefinition = {
  workflow: "W",
  entity: ORDER,
  state_field: "workflow_state",
  initial_state: "Draft",
  states: [{ name: "Draft", docstatus: 0, edit_roles: ["Sales User"] }],
  transitions: [{ name: "Approve", from: "Draft", to: "Draft", roles: ["Sales User"] }],
};

let stored: Doc;
/** What the server was asked to do, in order. */
let calls: { action: string; body: Doc }[];
/** Lets the searches answer; until then they stay open. */
let answer: () => void;
let orderHandlers: RequestHandler[];
let queryClient: ReturnType<typeof testQueryClient>;

beforeEach(() => {
  stored = { ...orderRecords[0] };
  calls = [];
  queryClient = testQueryClient();
  Element.prototype.scrollIntoView = vi.fn();
  const answered = new Promise<void>((resolve) => {
    answer = resolve;
  });
  const act = (action: string, change: Doc): Doc => {
    calls.push({ action, body: change });
    stored = { ...stored, ...change, version: Number(stored.version) + 1 };
    return stored;
  };
  orderHandlers = [
    http.get(PATH, () => HttpResponse.json(stored)),
    http.patch(PATH, async ({ request }) =>
      HttpResponse.json(act("save", (await request.json()) as Doc)),
    ),
    http.post(`${PATH}/actions/:action`, ({ params }) =>
      HttpResponse.json(act(String(params.action), {})),
    ),
  ];
  server.use(
    http.get(`/api/v1/resource/${ITEM}/search`, async ({ request }) => {
      await answered;
      const text = (new URL(request.url).searchParams.get("q") ?? "").toLowerCase();
      const items = itemRecords.filter((item) =>
        String(item.item_name).toLowerCase().includes(text),
      );
      return HttpResponse.json({ items });
    }),
    ...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }),
  );
});

/** Opens the order; the result takes it off the page again. */
function openOrder(
  options: { meta?: Partial<EntityMeta>; layout?: LayoutNode[] } = {},
): () => void {
  const meta = { ...orderMeta, workflow, ...options.meta };
  const formView: CompiledView = {
    ...orderFormView,
    layout: options.layout ?? orderFormView.layout,
  };
  // First match wins.
  server.use(...orderHandlers, ...fakeBackend(ORDER, { meta, formView }));
  const { unmount } = renderWithProviders(<FormView entity={ORDER} documentId="order-1" />, {
    queryClient,
  });
  useSessionStore.setState({ roles: ["Sales User"] });
  return unmount;
}

/** One tab per section of the usual layout: Main, Lines and Totals. */
const TABS: LayoutNode[] = [
  {
    tab: { id: "root", label: "Order" },
    children: ["Main", "Lines", "Totals"].map((label, index) => ({
      tab: { id: label, label },
      children: [orderFormView.layout[index] as LayoutNode],
    })),
  },
];

/** The live hint of somebody else's save. */
async function refetch(): Promise<void> {
  await act(async () => {
    await queryClient.invalidateQueries();
    // The components hear about the answer in the client's next turn.
    await new Promise<void>((resolve) => notifyManager.schedule(resolve));
  });
}

const item = (row: number): HTMLElement => screen.getByLabelText(`Item row ${row}`);

async function typeItem(user: UserEvent, row: number, text: string): Promise<void> {
  await screen.findByText("Bolt M8");
  act(() => item(row).focus());
  await user.keyboard(`${text}{Tab}`);
}

const click = (user: UserEvent, name: string): Promise<void> =>
  user.click(screen.getByRole("button", { name }));

const openTab = (user: UserEvent, name: string): Promise<void> =>
  user.click(screen.getByRole("tab", { name }));

const quantity = (row: number): HTMLElement => screen.getByLabelText(`Quantity row ${row}`);

async function setQuantity(user: UserEvent, row: number, value: string): Promise<void> {
  await user.clear(quantity(row));
  await user.type(quantity(row), value);
}

/** A request later than all that were sent before: whatever they do is done. */
async function serverIsIdle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve));
    await fetch(PATH);
    await fetch(PATH);
  });
}

const savedItems = (): unknown[] =>
  (calls[0]?.body.lines as Doc[] | undefined)?.map((line) => line.item) ?? [];

describe("saving while a typed name waits for its record", () => {
  beforeEach(() => {
    openOrder();
  });

  it("waits for the record and saves it", async () => {
    const user = userEvent.setup();
    await typeItem(user, 1, "nut");
    expect(screen.getByLabelText("Unsaved changes")).toBeInTheDocument();
    expect(hasUnsavedChanges()).toBe(true);
    await click(user, "Save");
    expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();
    expect(calls).toEqual([]);
    answer();
    await waitFor(() => expect(savedItems()).toEqual(["item-nut", "item-nut"]));
    await waitFor(() => expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument());
  });

  it.each([
    ["sku-1", "item-nut"],
    ["sku-10", "item-bolt"],
    ["item-2", "item-nut"],
  ])("takes the item with exactly the code “%s”", async (code, id) => {
    const codes = [
      { ...itemRecords[0], item_code: "SKU-10" },
      { ...itemRecords[1], item_code: "SKU-1" },
    ];
    server.use(
      http.get(`/api/v1/resource/${ITEM}/search`, () => HttpResponse.json({ items: codes })),
      ...fakeBackend(ITEM, {
        meta: { ...itemMeta, search_fields: ["item_code", "item_name"] },
        records: codes,
      }),
    );
    const user = userEvent.setup();
    await typeItem(user, 1, code);
    await click(user, "Save");
    await waitFor(() => expect(savedItems()[0]).toBe(id));
  });

  it("does not save without it: the cell says why and has the focus", async () => {
    const user = userEvent.setup();
    await typeItem(user, 2, "m8");
    await click(user, "Save");
    answer();
    await waitFor(() => expect(item(2)).toHaveFocus());
    expect(item(2)).toHaveTextContent("m8");
    expect(item(2)).toHaveAccessibleDescription(/“m8” matches several records/);
    await click(user, "Save");
    await waitFor(() => expect(item(2)).toHaveFocus());
    expect(calls).toEqual([]);
  });

  it.each([
    ["click", "[MouseLeft]"],
    ["tap", "[TouchA]"],
  ])("a %s on Save from the open list takes no match that nobody chose", async (_, keys) => {
    const user = userEvent.setup();
    answer();
    await screen.findByText("Bolt M8");
    act(() => item(2).focus());
    await user.keyboard("m8");
    expect(await screen.findAllByRole("option")).toHaveLength(2);
    await user.pointer({ keys, target: screen.getByRole("button", { name: "Save" }) });
    await waitFor(() =>
      expect(item(2)).toHaveAccessibleDescription(/“m8” matches several records/),
    );
    expect(item(2)).toHaveTextContent("m8");
    await serverIsIdle();
    expect(calls).toEqual([]);
  });

  it("a tap on Save from the open search waits for the record", async () => {
    const user = userEvent.setup();
    await screen.findByText("Bolt M8");
    // Something else to save: the old item must not go out with it.
    await setQuantity(user, 2, "77");
    act(() => item(1).focus());
    await user.keyboard("nut");
    await user.pointer({ keys: "[TouchA]", target: screen.getByRole("button", { name: "Save" }) });
    await serverIsIdle();
    expect(calls).toEqual([]);
    answer();
    await waitFor(() => expect(savedItems()).toEqual(["item-nut", "item-nut"]));
  });

  it("an action saves it first", async () => {
    const user = userEvent.setup();
    await typeItem(user, 1, "nut");
    await click(user, "Approve");
    answer();
    await waitFor(() => expect(calls.map(({ action }) => action)).toEqual(["save", "Approve"]));
    expect(savedItems()).toEqual(["item-nut", "item-nut"]);
  });

  it("an action does not run when no record was found", async () => {
    const user = userEvent.setup();
    await typeItem(user, 1, "zzz");
    await click(user, "Approve");
    answer();
    await waitFor(() => expect(item(1)).toHaveFocus());
    expect(calls).toEqual([]);
  });
});

describe("saving from a layout that does not show the name", () => {
  it("writes into the rows as they are by then when the tab was changed", async () => {
    openOrder({ layout: TABS });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Lines" }));
    await typeItem(user, 1, "nut");
    await openTab(user, "Main");
    await openTab(user, "Lines");
    await setQuantity(user, 2, "77");
    answer();
    await waitFor(() => expect(item(1)).toHaveTextContent("Nut M8"));
    expect(quantity(2)).toHaveValue("77");
    await click(user, "Save");
    await waitFor(() => expect(savedItems()).toEqual(["item-nut", "item-nut"]));
    expect((calls[0]?.body.lines as Doc[])[1]?.qty).toBe("77");
  });

  it.each([
    ["click", "[MouseLeft]"],
    ["tap", "[TouchA]"],
  ])("keeps the name when the %s that leaves the search opens another tab", async (_, keys) => {
    openOrder({ layout: TABS });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Lines" }));
    await screen.findByText("Bolt M8");
    act(() => item(1).focus());
    await user.keyboard("nut");
    await user.pointer({ keys, target: screen.getByRole("tab", { name: "Main" }) });
    await openTab(user, "Lines");
    expect(item(1)).toHaveTextContent("nut");
    answer();
    await waitFor(() => expect(item(1)).toHaveTextContent("Nut M8"));
  });

  it("saves the record from another tab", async () => {
    openOrder({ layout: TABS });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Lines" }));
    await typeItem(user, 1, "nut");
    await openTab(user, "Main");
    expect(item(1)).not.toBeVisible();
    await click(user, "Save");
    answer();
    await waitFor(() => expect(savedItems()).toEqual(["item-nut", "item-nut"]));
    expect(screen.getByRole("tab", { name: "Main" })).toHaveAttribute("aria-selected", "true");
  });

  it("opens the tab with a name nothing matches, also in a row that is new", async () => {
    openOrder({ layout: TABS });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Lines" }));
    await screen.findByText("Bolt M8");
    await click(user, "Add row");
    await typeItem(user, 3, "zzz");
    await openTab(user, "Main");
    await click(user, "Save");
    answer();
    await waitFor(() => expect(item(3)).toHaveFocus());
    expect(screen.getByRole("tab", { name: "Lines" })).toHaveAttribute("aria-selected", "true");
    expect(item(3)).toHaveTextContent("zzz");
    expect(calls).toEqual([]);
  });

  it("names the problem when the field is gone from the page", async () => {
    // Only wholesale orders show their lines.
    const fields = orderMeta.fields.map((field) =>
      field.name === "lines" ? { ...field, depends_on: "doc.currency_code == 'USD'" } : field,
    );
    openOrder({ meta: { fields } });
    const user = userEvent.setup();
    await typeItem(user, 1, "zzz");
    answer();
    await screen.findAllByText(/Nothing matches “zzz”/);
    await user.type(screen.getByRole("textbox", { name: "Currency" }), "X");
    await waitFor(() => expect(screen.queryByLabelText("Item row 1")).not.toBeInTheDocument());
    await click(user, "Save");
    expect(await screen.findByText(/not shown here.*Nothing matches “zzz”/)).toBeVisible();
    expect(calls).toEqual([]);
  });
});

describe("a save that waits, and a form that changes meanwhile", () => {
  /** A search that is open, and next to it an edit that has nothing to do with it. */
  async function typeAndEdit(user: UserEvent): Promise<void> {
    await typeItem(user, 1, "nut");
    await setQuantity(user, 2, "77");
  }

  it.each(["Save", "Approve"])("Discard calls %s off", async (action) => {
    openOrder();
    const user = userEvent.setup();
    await typeAndEdit(user);
    await click(user, action);
    await click(user, "Discard");
    answer();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    await serverIsIdle();
    expect(calls).toEqual([]);
    expect(item(1)).toHaveTextContent("Bolt M8");
    expect(quantity(2)).toHaveValue("10");
  });

  it("Discard shows what a colleague saved meanwhile", async () => {
    openOrder();
    const user = userEvent.setup();
    await typeItem(user, 1, "nut");
    await click(user, "Save");
    stored = { ...stored, reference: "Theirs", version: 2 };
    await refetch();
    expect(screen.getByLabelText("Reference")).toHaveValue("Spring");
    await click(user, "Discard");
    await waitFor(() => expect(screen.getByLabelText("Reference")).toHaveValue("Theirs"));
    expect(screen.queryByText("This record was changed by someone else.")).not.toBeInTheDocument();
    answer();
    await serverIsIdle();
    expect(calls).toEqual([]);
  });

  it("leaving calls it off", async () => {
    const leave = openOrder();
    const user = userEvent.setup();
    await typeAndEdit(user);
    await click(user, "Save");
    leave();
    answer();
    await serverIsIdle();
    expect(calls).toEqual([]);
  });

  it("a second Save does not save twice", async () => {
    openOrder();
    const user = userEvent.setup();
    await typeAndEdit(user);
    await click(user, "Save");
    // Enter in a field does the same; the button is disabled by now.
    const form = item(1).closest("form");
    if (form !== null) fireEvent.submit(form);
    answer();
    await waitFor(() => expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument());
    await serverIsIdle();
    expect(calls).toHaveLength(1);
  });

  it("Reload calls it off as soon as it is asked for", async () => {
    openOrder();
    const user = userEvent.setup();
    await typeAndEdit(user);
    stored = { ...stored, reference: "Theirs", version: 2 };
    await refetch();
    await screen.findByText("This record was changed by someone else.");
    await click(user, "Save");
    // The new copy takes its time, and the search answers before it.
    let reloaded = (): void => undefined;
    const held = new Promise<void>((resolve) => {
      reloaded = resolve;
    });
    server.use(
      http.get(
        PATH,
        async () => {
          await held;
          return HttpResponse.json(stored);
        },
        { once: true },
      ),
    );
    await click(user, "Reload");
    answer();
    await waitFor(() => expect(item(1)).toHaveTextContent("Nut M8"));
    reloaded();
    await waitFor(() => expect(screen.getByLabelText("Reference")).toHaveValue("Theirs"));
    await serverIsIdle();
    expect(calls).toEqual([]);
    expect(item(1)).toHaveTextContent("Bolt M8");
  });

  it("goes out for the version it was asked for when a colleague was faster", async () => {
    openOrder();
    const user = userEvent.setup();
    await typeItem(user, 1, "nut");
    await click(user, "Save");
    stored = { ...stored, reference: "Theirs", version: 2 };
    await refetch();
    answer();
    // So the server can refuse it, instead of losing their change.
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]?.body.version).toBe(1);
  });

  it("cancelling the document saves the typed name first", async () => {
    stored = { ...stored, docstatus: 1 };
    const fields = orderMeta.fields.map((field) =>
      field.name === "lines" ? { ...field, allow_on_submit: true } : field,
    );
    openOrder({ meta: { fields, workflow: null, is_submittable: true } });
    const user = userEvent.setup();
    await typeItem(user, 1, "nut");
    await click(user, "Cancel");
    await user.click(await screen.findByRole("button", { name: "Cancel document" }));
    answer();
    await waitFor(() => expect(calls.map(({ action }) => action)).toEqual(["save", "cancel"]));
    expect(savedItems()).toEqual(["item-nut", "item-nut"]);
  });
});

describe("other values arriving meanwhile", () => {
  beforeEach(() => {
    openOrder();
  });

  it("Discard takes the typed name away too", async () => {
    const user = userEvent.setup();
    await typeItem(user, 1, "nut");
    await click(user, "Discard");
    answer();
    await waitFor(() => expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument());
    expect(await screen.findByText("Bolt M8")).toBeInTheDocument();
    expect(item(1)).toHaveTextContent("Bolt M8");
  });

  it("a colleague's change does not wipe it", async () => {
    const user = userEvent.setup();
    await typeItem(user, 1, "zzz");
    stored = { ...stored, lines: LINES.slice(1), version: 2 };
    await refetch();
    expect(item(1)).toHaveTextContent("zzz");
    expect(item(2)).toBeInTheDocument();
  });
});
