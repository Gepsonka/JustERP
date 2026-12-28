/** Failed saves are seen, live updates never touch an open edit (#108). */
import {
  I18nProvider,
  useSessionStore,
  type CompiledView,
  type EntityMeta,
  type WorkflowDefinition,
} from "@justerp/engine";
import { notifyManager, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NavigationGuard } from "../app/NavigationGuard.js";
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
import { renderWithProviders, testI18nMessages, testQueryClient } from "../test/render.js";
import { usePhoneViewport } from "../test/viewport.js";
import { FormView } from "./FormView.js";

type Doc = Record<string, unknown>;
interface SaveError {
  status: number;
  body: Doc;
}

const PATH = `/api/v1/resource/${ORDER}/order-1`;
const requiredReference: EntityMeta = {
  ...orderMeta,
  fields: orderMeta.fields.map((field) =>
    field.name === "reference" ? { ...field, required: true } : field,
  ),
};

const workflow: WorkflowDefinition = {
  workflow: "W",
  entity: ORDER,
  state_field: "workflow_state",
  initial_state: "Draft",
  states: [{ name: "Draft", docstatus: 0, edit_roles: ["Sales User"] }],
  transitions: [{ name: "Approve", from: "Draft", to: "Draft", roles: ["Sales User"] }],
};

/** The document as the server has it; tests change it like a colleague would. */
let stored: Doc;
let saved: Doc[];
let failWith: SaveError | null;
let queryClient: ReturnType<typeof testQueryClient>;

function openOrder(
  options: { meta?: EntityMeta; formView?: CompiledView; workflow?: WorkflowDefinition } = {},
): void {
  const meta = { ...(options.meta ?? requiredReference), workflow: options.workflow ?? null };
  server.use(
    // First match wins: these play the server that other users change too.
    http.get(PATH, () => HttpResponse.json(stored)),
    http.patch(PATH, async ({ request }) => {
      if (failWith !== null) return HttpResponse.json(failWith.body, { status: failWith.status });
      const body = (await request.json()) as Doc;
      if (body.version !== stored.version) {
        return HttpResponse.json({ title: "modified concurrently" }, { status: 409 });
      }
      saved.push(body);
      stored = { ...stored, ...body, version: Number(stored.version) + 1 };
      return HttpResponse.json(stored);
    }),
    ...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }),
    ...fakeBackend(ORDER, { meta, formView: options.formView ?? orderFormView, records: [] }),
  );
  renderWithProviders(<FormView entity={ORDER} documentId="order-1" />, { queryClient });
}

/** A colleague saves; the live hint makes this page refetch. */
async function colleagueSaves(change: Doc): Promise<void> {
  stored = { ...stored, ...change, version: Number(stored.version) + 1 };
  await act(async () => {
    await queryClient.invalidateQueries();
    // The components hear about the answer in the client's next turn.
    await new Promise<void>((resolve) => notifyManager.schedule(resolve));
  });
}

async function openRow(user: UserEvent, row: number): Promise<HTMLElement> {
  await user.click(await screen.findByRole("button", { name: new RegExp(`Edit row ${row}`) }));
  return screen.findByRole("dialog");
}

function save(user: UserEvent): Promise<void> {
  return user.click(screen.getByRole("button", { name: "Save" }));
}

/** The form's own message; other panels may show alerts of theirs. */
async function findProblem(text: string): Promise<HTMLElement> {
  const alert = (await screen.findByText(new RegExp(text))).closest<HTMLElement>('[role="alert"]');
  if (alert === null) throw new Error("the message is not an alert");
  return alert;
}

const LINES = orderRecords[0]?.lines as Doc[];

beforeEach(() => {
  stored = { ...orderRecords[0] };
  saved = [];
  failWith = null;
  queryClient = testQueryClient();
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("live updates while a row is open", () => {
  beforeEach(usePhoneViewport);

  it("never moves the typed value to another row when a colleague removes this one", async () => {
    const user = userEvent.setup();
    openOrder();
    const sheet = await openRow(user, 1);
    const quantity = within(sheet).getByRole("textbox", { name: /Quantity/ });
    await user.clear(quantity);
    await user.type(quantity, "999");

    await colleagueSaves({ lines: LINES.slice(1) });

    expect(sheet).toHaveTextContent("Lines: row 1 of 2");
    expect(quantity).toHaveValue("999");
    await user.click(within(sheet).getByRole("button", { name: "Done" }));
    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();
    await save(user);
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    expect(saved).toEqual([]);
    expect(stored.lines).toEqual(LINES.slice(1));
  });

  it("does not overwrite a colleague's change to the same row", async () => {
    const user = userEvent.setup();
    openOrder();
    const sheet = await openRow(user, 1);
    await user.type(within(sheet).getByRole("textbox", { name: /Quantity/ }), "0");
    const theirs = [{ ...LINES[0], qty: "77" }, LINES[1]];

    await colleagueSaves({ lines: theirs });
    await user.click(within(sheet).getByRole("button", { name: "Done" }));
    await save(user);

    await waitFor(() =>
      expect(screen.getByRole("alertdialog", { name: /changed by someone else/i })).toHaveFocus(),
    );
    expect(stored.lines).toEqual(theirs);
  });

  it("holds an update back while a row is only being read, and shows it afterwards", async () => {
    const user = userEvent.setup();
    openOrder();
    const sheet = await openRow(user, 1);

    await colleagueSaves({ lines: [LINES[1], { ...LINES[0], qty: "5" }] });
    // The rows behind the sheet stay as they are, in number and in order.
    expect(sheet).toHaveTextContent("Lines: row 1 of 2");
    expect(within(sheet).getByRole("textbox", { name: /Quantity/ })).toHaveValue("4");

    await user.click(within(sheet).getByRole("button", { name: "Done" }));
    expect(await screen.findByRole("button", { name: /Edit row 2.*Quantity 5/ })).toBeVisible();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });
});

describe("live updates while a number field is typed into", () => {
  it("keeps the typed amount and raises the conflict", async () => {
    const user = userEvent.setup();
    openOrder();
    const amount = await screen.findByRole("textbox", { name: "Tax total" });
    await user.clear(amount);
    await user.type(amount, "9");

    await colleagueSaves({ tax_total: "3.00" });

    expect(amount).toHaveValue("9");
    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();
  });
});

describe.each(["phone", "desktop"])("a failed save on a %s", (device) => {
  beforeEach(() => {
    if (device === "phone") usePhoneViewport();
  });

  async function change(user: UserEvent, text: string): Promise<HTMLElement> {
    const reference = await screen.findByRole("textbox", { name: /Reference/ });
    await user.clear(reference);
    if (text !== "") await user.type(reference, text);
    return reference;
  }

  it("moves to the first invalid field", async () => {
    const user = userEvent.setup();
    openOrder();
    const reference = await change(user, "");
    await save(user);

    await waitFor(() => expect(reference).toHaveFocus());
    expect(vi.mocked(Element.prototype.scrollIntoView).mock.instances).toContain(reference);
  });

  it("moves to a field the server refused", async () => {
    const user = userEvent.setup();
    openOrder();
    const reference = await change(user, "Taken");
    failWith = {
      status: 400,
      body: { title: "Invalid", errors: [{ field: "reference", message: "is taken" }] },
    };
    await save(user);

    await waitFor(() => expect(reference).toHaveFocus());
    expect(reference).toHaveAccessibleDescription("is taken");
  });

  it("moves to the server's message", async () => {
    const user = userEvent.setup();
    openOrder();
    await change(user, "X");
    failWith = { status: 500, body: { title: "Out of paper" } };
    await save(user);

    const problem = await findProblem("Out of paper");
    await waitFor(() => expect(problem).toHaveFocus());
  });

  it("moves to the conflict notice", async () => {
    const user = userEvent.setup();
    openOrder();
    await change(user, "X");
    stored = { ...stored, version: 7 };
    await save(user);

    const notice = await screen.findByRole("alertdialog", { name: /changed by someone else/i });
    await waitFor(() => expect(notice.contains(document.activeElement)).toBe(true));
  });

  it("moves to the message of a failed workflow action", async () => {
    const user = userEvent.setup();
    openOrder({ workflow });
    act(() => useSessionStore.setState({ roles: ["Sales User"] }));
    server.use(
      http.post(`${PATH}/actions/Approve`, () =>
        HttpResponse.json({ title: "Not your turn" }, { status: 403 }),
      ),
    );
    await user.click(await screen.findByRole("button", { name: "Approve" }));

    const problem = await findProblem("Not your turn");
    await waitFor(() => expect(problem).toHaveFocus());
  });
});

describe("a step refused because of a row", () => {
  const REASON = "must not be negative";
  it.each([
    ["a cell", "lines[1]", `Invalid lines[1].qty: ${REASON}`, null, `Row 2, Quantity: ${REASON}`],
    ["a row", "lines[1]", REASON, null, `Lines, row 2: ${REASON}`],
    [
      "a cell the server words twice",
      "lines[1].item",
      "item is unknown or deleted",
      // As purchasing and stock entries answer.
      "Invalid purchasing.PurchaseOrder document: lines[1].item points at an unknown item",
      "Row 2: item is unknown or deleted",
    ],
  ])("names %s once, without the server's path", async (_which, field, message, detail, shown) => {
    const user = userEvent.setup();
    openOrder({ workflow });
    act(() => useSessionStore.setState({ roles: ["Sales User"] }));
    const errors = [{ field, message }];
    server.use(
      http.post(`${PATH}/actions/Approve`, () =>
        HttpResponse.json(
          { title: "Invalid request", detail: detail ?? message, errors },
          { status: 400 },
        ),
      ),
    );
    await user.click(await screen.findByRole("button", { name: "Approve" }));

    expect(await screen.findAllByText(shown)).toHaveLength(1);
    const page = document.body.textContent;
    expect(page).not.toMatch(/lines\[1\]|purchasing\.PurchaseOrder|unknown item/);
    expect(page.split(message.replace(/^Invalid \S+ /, ""))).toHaveLength(2);
  });
});

describe("problems that are not on screen", () => {
  it("names a problem in a field the layout does not show", async () => {
    const user = userEvent.setup();
    stored = { ...stored, reference: null };
    openOrder({
      formView: {
        ...orderFormView,
        layout: [{ field: { id: "f_currency", field: "currency_code" } }],
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "Currency" }), "X");
    await save(user);

    const problem = await findProblem("Reference is required");
    await waitFor(() => expect(problem).toHaveFocus());
  });

  it("opens the tab that holds the problem", async () => {
    const user = userEvent.setup();
    stored = { ...stored, reference: null };
    openOrder({
      formView: {
        ...orderFormView,
        layout: [
          {
            tab: { id: "root", label: "Order" },
            children: [
              {
                tab: { id: "money", label: "Money" },
                children: [{ field: { id: "f_currency", field: "currency_code" } }],
              },
              {
                tab: { id: "more", label: "More" },
                children: [{ field: { id: "f_reference", field: "reference" } }],
              },
            ],
          },
        ],
      },
    });
    await user.type(await screen.findByRole("textbox", { name: "Currency" }), "X");
    await save(user);

    await waitFor(() => expect(screen.getByRole("textbox", { name: /Reference/ })).toHaveFocus());
    expect(screen.getByRole("tab", { name: "More" })).toHaveAttribute("aria-selected", "true");
  });
});

describe("problems inside a row", () => {
  it("marks the card, and explains the problem at the field in the sheet", async () => {
    usePhoneViewport();
    const user = userEvent.setup();
    openOrder();
    const sheet = await openRow(user, 2);
    await user.clear(within(sheet).getByRole("textbox", { name: /Quantity/ }));
    await user.click(within(sheet).getByRole("button", { name: "Done" }));
    await save(user);

    const card = screen.getByRole("button", { name: /Edit row 2/ });
    await waitFor(() => expect(card).toHaveFocus());
    expect(card).toHaveTextContent("Quantity is required");
    expect(screen.getByRole("button", { name: /Edit row 1/ })).not.toHaveTextContent("required");
    await user.click(card);
    expect(await screen.findByRole("textbox", { name: /Quantity/ })).toHaveAccessibleDescription(
      "Quantity is required",
    );
    expect(saved).toEqual([]);
  });

  it("puts a server error for a cell into the grid where it belongs", async () => {
    failWith = {
      status: 400,
      body: { title: "Invalid", errors: [{ field: "lines[1].qty", message: "is too much" }] },
    };
    const user = userEvent.setup();
    openOrder();
    await user.type(await screen.findByLabelText("Quantity row 2"), "0");
    await save(user);

    await waitFor(() => expect(screen.getByLabelText("Quantity row 2")).toHaveFocus());
    expect(screen.getByLabelText("Quantity row 2")).toHaveAccessibleDescription(
      "Row 2, Quantity: is too much",
    );
    expect(screen.getByLabelText("Quantity row 1")).not.toHaveAccessibleDescription();
  });
});

describe("a problem in a column the grid does not show", () => {
  const itemsOnly: CompiledView = {
    ...orderFormView,
    layout: [
      { field: { id: "f_reference", field: "reference" } },
      {
        field: { id: "f_lines", field: "lines" },
        children: [{ column: { id: "c_item", field: "item" } }],
      },
    ],
  };

  async function expectShownOnce(user: UserEvent, text: string): Promise<void> {
    await waitFor(() => expect(screen.getByRole("button", { name: "Open row 2" })).toHaveFocus());
    expect(screen.getAllByText(new RegExp(text))).toHaveLength(1);
    expect(await findProblem(text)).toBeVisible();
    expect(screen.queryByText(/Not saved/)).not.toBeInTheDocument();
    // From there the field is one key away.
    await user.keyboard("{Enter}");
    const sheet = await screen.findByRole("dialog");
    expect(within(sheet).getByRole("textbox", { name: /Quantity/ })).toBeInvalid();
  }

  it("is said once, at its row, when the server finds it", async () => {
    failWith = {
      status: 400,
      body: { title: "Invalid", errors: [{ field: "lines[1].qty", message: "is too much" }] },
    };
    const user = userEvent.setup();
    openOrder({ formView: itemsOnly });
    await user.type(await screen.findByRole("textbox", { name: /Reference/ }), "X");
    await save(user);
    await expectShownOnce(user, "Row 2, Quantity: is too much");
  });

  it("is said once, at its row, when something required is missing", async () => {
    stored = { ...stored, lines: [LINES[0], { ...LINES[1], qty: null }] };
    const user = userEvent.setup();
    openOrder({ formView: itemsOnly });
    await user.type(await screen.findByRole("textbox", { name: /Reference/ }), "X");
    await save(user);
    await expectShownOnce(user, "Row 2: Quantity is required");
    expect(saved).toEqual([]);
  });
});

describe("where a server error shows", () => {
  async function saveFailing(errors: { field: string; message: string }[]): Promise<void> {
    failWith = { status: 400, body: { title: "Invalid test.Order document", errors } };
    const user = userEvent.setup();
    openOrder();
    await user.type(await screen.findByLabelText("Quantity row 2"), "0");
    await save(user);
  }

  it("reads the cell out of the message, and says it once, with row and label", async () => {
    await saveFailing([
      { field: "lines[1]", message: "Invalid lines[1].qty: must not be negative." },
    ]);

    const cell = screen.getByLabelText("Quantity row 2");
    await waitFor(() => expect(cell).toHaveAttribute("aria-invalid", "true"));
    expect(screen.getAllByText(/must not be negative/)).toHaveLength(1);
    expect(screen.getByText(/must not be negative/)).toHaveTextContent(
      "Row 2, Quantity: must not be negative.",
    );
    expect(document.body).not.toHaveTextContent("lines[1]");
  });

  it("names table and row when no cell is to blame", async () => {
    await saveFailing([{ field: "lines[1]", message: "is a duplicate" }]);
    expect(await findProblem("Lines, row 2: is a duplicate")).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("lines[1]");
  });

  it("does not repeat an error about the whole document", async () => {
    await saveFailing([{ field: "body", message: "This value is not valid." }]);
    expect(await findProblem("This value is not valid.")).toBeInTheDocument();
    expect(screen.getAllByText(/This value is not valid/)).toHaveLength(1);
    expect(document.body).not.toHaveTextContent("body:");
  });

  it("says at the cell what is missing before anything is sent", async () => {
    const user = userEvent.setup();
    openOrder();
    await user.clear(await screen.findByLabelText("Quantity row 2"));
    await save(user);
    const cell = screen.getByLabelText("Quantity row 2");
    await waitFor(() => expect(cell).toHaveFocus());
    expect(cell).toHaveAccessibleDescription(/Quantity is required/);
    expect(saved).toEqual([]);
  });
});

describe("the totals below the rows", () => {
  const openAmount: EntityMeta = {
    ...orderMeta,
    fields: [
      ...orderMeta.fields,
      {
        name: "open_amount",
        type: "currency",
        label: "Open amount",
        depends_on: "doc.status and doc.status != 'Draft'",
      },
    ],
  };
  const formView: CompiledView = {
    ...orderFormView,
    layout: [...orderFormView.layout, { field: { id: "f_open", field: "open_amount" } }],
  };

  it("leave out an amount that does not apply yet", async () => {
    openOrder({ meta: openAmount, formView });
    const totals = await screen.findByRole("region", { name: "Totals" });
    expect(totals).toHaveTextContent(/^Tax total\$2.00Grand total\$1,026.90$/);
  });

  it("emphasise the grand total, not what comes last", async () => {
    stored = { ...stored, status: "Completed", open_amount: "26.90" };
    openOrder({ meta: openAmount, formView });
    const totals = await screen.findByRole("region", { name: "Totals" });
    expect(totals).toHaveTextContent("Open amount$26.90");
    expect(
      within(totals)
        .getAllByRole("strong")
        .map((text) => text.textContent),
    ).toEqual(["Grand total", "$1,026.90"]);
  });

  it("show below the first table only", async () => {
    const extra = { ...orderMeta.fields.find(({ name }) => name === "lines")!, name: "returns" };
    openOrder({
      meta: { ...orderMeta, fields: [...orderMeta.fields, { ...extra, label: "Returns" }] },
      formView: {
        ...orderFormView,
        layout: [...orderFormView.layout, { field: { id: "f_returns", field: "returns" } }],
      },
    });
    expect(await screen.findByRole("grid", { name: "Returns" })).toBeInTheDocument();
    expect(screen.getAllByRole("region", { name: "Totals" })).toHaveLength(1);
  });
});

describe("a form without changes", () => {
  it("does not count as changed when a new one shows read-only fields", async () => {
    const meta: EntityMeta = {
      ...orderMeta,
      fields: orderMeta.fields.map((field) =>
        field.name === "tax_total" ? { ...field, read_only: true } : field,
      ),
    };
    server.use(...fakeBackend(ORDER, { meta, formView: orderFormView, records: [] }));
    renderWithProviders(<FormView entity={ORDER} documentId={null} />);
    expect(await screen.findByRole("textbox", { name: "Tax total" })).toHaveAttribute("readonly");
    // Typing and taking it back makes the form compare itself with its start.
    const user = userEvent.setup();
    const total = screen.getByRole("textbox", { name: "Grand total" });
    await user.type(total, "5");
    expect(screen.getByLabelText("Unsaved changes")).toBeInTheDocument();
    await user.clear(total);
    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("is clean again after an edit was taken back, with a computed field on it", async () => {
    openOrder({
      meta: {
        ...orderMeta,
        fields: [...orderMeta.fields, { name: "margin", type: "computed", label: "Margin" }],
      },
      formView: {
        ...orderFormView,
        layout: [...orderFormView.layout, { field: { id: "f_margin", field: "margin" } }],
      },
    });
    const user = userEvent.setup();
    const total = await screen.findByRole("textbox", { name: "Tax total" });
    await user.type(total, "5");
    expect(screen.getByLabelText("Unsaved changes")).toBeInTheDocument();
    await user.type(total, "{Backspace}");
    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();
  });
});

describe("a workflow action with unsaved input", () => {
  /** What the server was asked to do, in order. */
  let calls: Doc[];

  async function openEdited(user: UserEvent, text: string): Promise<HTMLElement> {
    calls = [];
    openOrder({ workflow });
    act(() => useSessionStore.setState({ roles: ["Sales User"] }));
    server.use(
      http.post(`${PATH}/actions/Approve`, async ({ request }) => {
        const body = (await request.json()) as Doc;
        calls.push({ ...body, on: stored.reference });
        stored = { ...stored, version: Number(stored.version) + 1 };
        return HttpResponse.json(stored);
      }),
    );
    const reference = await screen.findByRole("textbox", { name: /Reference/ });
    await user.clear(reference);
    if (text !== "") await user.type(reference, text);
    return reference;
  }

  it("saves first and acts on the saved version", async () => {
    const user = userEvent.setup();
    const version = Number(stored.version);
    const reference = await openEdited(user, "Corrected");
    await user.click(screen.getByRole("button", { name: "Approve" }));

    await waitFor(() => expect(calls).toEqual([{ version: version + 1, on: "Corrected" }]));
    expect(saved).toHaveLength(1);
    await waitFor(() => expect(reference).toBeEnabled());
    expect(reference).toHaveValue("Corrected");
    expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("does not save when there is nothing to save", async () => {
    const user = userEvent.setup();
    const reference = await openEdited(user, String(stored.reference));
    await waitFor(() => expect(screen.queryByLabelText("Unsaved changes")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(saved).toEqual([]);
    expect(reference).toBeInTheDocument();
  });

  it("does not run when the input is invalid, and shows where", async () => {
    const user = userEvent.setup();
    const reference = await openEdited(user, "");
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(reference).toHaveFocus());
    expect(calls).toEqual([]);
  });

  it("does not run when the server refuses the save, and keeps the input", async () => {
    const user = userEvent.setup();
    failWith = { status: 500, body: { title: "Out of paper" } };
    const reference = await openEdited(user, "Mine");
    await user.click(screen.getByRole("button", { name: "Approve" }));

    const problem = await findProblem("Out of paper");
    await waitFor(() => expect(problem).toHaveFocus());
    expect(calls).toEqual([]);
    expect(reference).toHaveValue("Mine");
    expect(reference).toBeEnabled();
  });
});

describe("a new record", () => {
  it("opens its own page after saving, without a question", async () => {
    const created = { ...orderRecords[0], id: "order-9" };
    server.use(
      http.post(`/api/v1/resource/${ORDER}`, () => HttpResponse.json(created, { status: 201 })),
      ...fakeBackend(ITEM, { meta: itemMeta, records: itemRecords }),
      ...fakeBackend(ORDER, { meta: orderMeta, formView: orderFormView, records: [created] }),
    );
    const router = createMemoryRouter(
      [
        {
          path: "/new",
          element: (
            <>
              <FormView entity={ORDER} documentId={null} />
              <NavigationGuard />
            </>
          ),
        },
        { path: "/app/:entity/:id", element: <h1>Its own page</h1> },
      ],
      { initialEntries: ["/new"] },
    );
    useSessionStore.getState().setSession({ tenantId: "t", userId: "u", accessToken: "token" });
    render(
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLanguage="en" initialMessages={testI18nMessages()}>
          <RouterProvider router={router} />
        </I18nProvider>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: /Reference/ }), "New");
    await save(user);
    expect(await screen.findByRole("heading", { name: "Its own page" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/app/${ORDER}/order-9`);
  });
});

describe("a moment", () => {
  const WHEN = "2026-07-15T10:00:07.250000+00:00";
  const at: EntityMeta["fields"][number] = { name: "at", type: "datetime", label: "Pickup" };
  const meta: EntityMeta = { ...requiredReference, fields: [...requiredReference.fields, at] };
  const formView: CompiledView = {
    ...orderFormView,
    layout: [...orderFormView.layout, { field: { id: "f_at", field: "at" } }],
  };

  beforeEach(() => vi.stubEnv("TZ", "Europe/Budapest"));
  afterEach(() => vi.unstubAllEnvs());

  it("is shown in local time and goes back unchanged when only another field was edited", async () => {
    const user = userEvent.setup();
    stored = { ...stored, at: WHEN };
    openOrder({ meta, formView });
    const pickup = await screen.findByLabelText<HTMLInputElement>("Pickup");
    expect(pickup.value).toMatch(/^2026-07-15T12:00:07/);
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: /Reference/ }), "!");
    await save(user);
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]?.at).toBe(WHEN);
  });
});

describe("a field the person empties", () => {
  it("goes out as null, alone, and the notice of unsaved changes follows it", async () => {
    const user = userEvent.setup();
    stored = { ...stored, order_date: "2026-03-04" };
    openOrder();
    await user.click(await screen.findByRole("button", { name: "Clear Order date" }));
    expect(screen.getByText("Unsaved changes")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "Clear Order date" }));
    await save(user);
    await waitFor(() => expect(saved).toHaveLength(1));
    const emptied = Object.entries(saved[0] ?? {}).filter(([, value]) => value === null);
    expect(emptied).toEqual([["order_date", null]]);
  });

  it("goes out as null when it was filled just before, on the same page", async () => {
    const user = userEvent.setup();
    const meta = {
      ...orderMeta,
      fields: orderMeta.fields.map((f) => (f.name === "reference" ? { ...f, required: false } : f)),
    };
    stored = { ...stored, reference: null };
    openOrder({ meta });
    const reference = await screen.findByRole("textbox", { name: /Reference/ });
    await user.type(reference, "Summer");
    await save(user);
    await waitFor(() => expect(saved).toHaveLength(1));
    await waitFor(() => expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument());

    await user.clear(reference);
    await save(user);
    await waitFor(() => expect(saved).toHaveLength(2));
    expect(saved.map((body) => body.reference)).toEqual(["Summer", null]);
  });

  it("goes out as null for the id of another document and of its line (issue #501)", async () => {
    usePhoneViewport();
    const user = userEvent.setup();
    const id = "01a2b3f6-aacb-72ea-8a06-b47ec7c62c57";
    const idField = { type: "data", holds_id: true };
    const meta = {
      ...orderMeta,
      fields: orderMeta.fields.map((f) => {
        if (f.name === "reference") return { ...f, ...idField };
        if (f.name !== "lines") return f;
        const cells = [
          { name: "source_line", label: "Source line", ...idField },
          ...(f.options as { fields: object[] }).fields,
        ];
        return { ...f, options: { fields: cells } };
      }),
    } as EntityMeta;
    stored = { ...stored, reference: id, lines: [{ ...LINES[0], source_line: id }, LINES[1]] };
    openOrder({ meta });
    await user.clear(await screen.findByRole("textbox", { name: /Reference/ }));
    const sheet = await openRow(user, 1);
    await user.clear(within(sheet).getByRole("textbox", { name: /Source line/ }));
    await user.click(within(sheet).getByRole("button", { name: "Done" }));
    await save(user);

    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]).toMatchObject({ reference: null });
    expect((saved[0]?.lines as Doc[])[0]).toMatchObject({ id: "line-1", source_line: null });
  });

  it("may stay blank on a new document though the server needs a value", async () => {
    const user = userEvent.setup();
    let made: Doc | null = null;
    const meta: EntityMeta = {
      ...orderMeta,
      fields: orderMeta.fields.map((f) =>
        ["order_date", "currency_code"].includes(f.name) ? { ...f, needs_value: true } : f,
      ),
    };
    server.use(
      http.post(`/api/v1/resource/${ORDER}`, async ({ request }) => {
        made = (await request.json()) as Doc;
        return HttpResponse.json({ ...made, id: "order-9", version: 1 }, { status: 201 });
      }),
      ...fakeBackend(ORDER, { meta, formView: orderFormView, records: [] }),
    );
    renderWithProviders(<FormView entity={ORDER} documentId={null} />, { queryClient });
    await user.type(await screen.findByRole("textbox", { name: /Reference/ }), "New");
    expect(screen.getByText("Order date", { selector: "label" })).toHaveTextContent("Order date *");
    await save(user);
    await waitFor(() => expect(made).not.toBeNull());
    expect(made).not.toHaveProperty("order_date");
  });

  it("says at the field that it needs a value when the server answers 422", async () => {
    const user = userEvent.setup();
    stored = { ...stored, order_date: "2026-03-04" };
    failWith = {
      status: 422,
      body: {
        title: "Unprocessable",
        detail: "Must not be empty: Order date.",
        errors: [{ field: "order_date", code: "required", message: "This field is required." }],
      },
    };
    openOrder();
    await user.click(await screen.findByRole("button", { name: "Clear Order date" }));
    await save(user);
    expect(await findProblem("This field is required")).toBeVisible();
    expect(screen.getByLabelText("Order date")).toHaveAccessibleDescription(
      /This field is required/,
    );
    expect(screen.getByText("Unsaved changes")).toBeVisible();
  });
});
