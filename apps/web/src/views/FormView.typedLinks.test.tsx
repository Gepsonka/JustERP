/** A name typed into a link field is never left out of what is saved (#414). */
import { useSessionStore, type WorkflowDefinition } from "@justerp/engine";
import { notifyManager } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { hasUnsavedChanges } from "../app/unsavedChanges.js";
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
  server.use(
    http.get(PATH, () => HttpResponse.json(stored)),
    http.patch(PATH, async ({ request }) =>
      HttpResponse.json(act("save", (await request.json()) as Doc)),
    ),
    http.post(`${PATH}/actions/Approve`, () => HttpResponse.json(act("Approve", {}))),
    http.get(`/api/v1/resource/${ITEM}/search`, async ({ request }) => {
      await answered;
      const text = (new URL(request.url).searchParams.get("q") ?? "").toLowerCase();
      const items = itemRecords.filter((item) =>
        String(item.item_name).toLowerCase().includes(text),
      );
      return HttpResponse.json({ items });
    }),
    ...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }),
    ...fakeBackend(ORDER, { meta: { ...orderMeta, workflow }, formView: orderFormView }),
  );
  renderWithProviders(<FormView entity={ORDER} documentId="order-1" />, { queryClient });
  useSessionStore.setState({ roles: ["Sales User"] });
});

const item = (row: number): HTMLElement => screen.getByLabelText(`Item row ${row}`);

async function typeItem(user: UserEvent, row: number, text: string): Promise<void> {
  await screen.findByText("Bolt M8");
  act(() => item(row).focus());
  await user.keyboard(`${text}{Tab}`);
}

const click = (user: UserEvent, name: string): Promise<void> =>
  user.click(screen.getByRole("button", { name }));

const savedItems = (): unknown[] =>
  (calls[0]?.body.lines as Doc[] | undefined)?.map((line) => line.item) ?? [];

describe("saving while a typed name waits for its record", () => {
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

describe("other values arriving meanwhile", () => {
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
    await act(async () => {
      await queryClient.invalidateQueries();
      await new Promise<void>((resolve) => notifyManager.schedule(resolve));
    });
    expect(item(1)).toHaveTextContent("zzz");
    expect(item(2)).toBeInTheDocument();
  });
});
