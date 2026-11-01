import { http, HttpResponse } from "msw";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { axe } from "vitest-axe";
import { describe, expect, it, vi } from "vitest";
import { useSessionStore, type CompiledView, type EntityMeta } from "@justerp/engine";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";
import { useUiStore } from "@justerp/engine";
import { amendedFromOf, docStatusOf } from "./LifecycleActions.js";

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

const ENTITY = "test.Order";

const orderFields: EntityMeta["fields"] = [
  {
    name: "customer_name",
    type: "data",
    label: "Customer name",
    required: true,
    in_list_view: true,
  },
  { name: "phone", type: "data", label: "Phone", allow_on_submit: true },
  { name: "notes", type: "text", label: "Notes" },
];

function orderMeta(overrides?: Partial<EntityMeta>): EntityMeta {
  return {
    key: ENTITY,
    module: "test",
    table: "test.order",
    label: "Order",
    title_field: "customer_name",
    search_fields: ["customer_name"],
    metadata_version: 1,
    is_submittable: true,
    fields: orderFields,
    views: {},
    ...overrides,
  };
}

const orderFormView: CompiledView = {
  key: `${ENTITY}.form`,
  view_type: "form",
  layout: [
    {
      section: { id: "sec_main", label: "Main", columns: 2 },
      children: [
        { field: { id: "f_customer_name", field: "customer_name" } },
        { field: { id: "f_phone", field: "phone" } },
      ],
    },
    {
      section: { id: "sec_notes", label: "Notes", columns: 1 },
      children: [{ field: { id: "f_notes", field: "notes" } }],
    },
  ],
};

interface ActionCall {
  action: string;
  body: Record<string, unknown>;
  key: string | null;
}

interface OrderState {
  records: Record<string, unknown>[];
  actions: ActionCall[];
  comments: Record<string, unknown>[];
  /** Fail the next action once: an HTTP failure or a network error. */
  failNextAction?: { status: number; body: unknown } | "network";
}

function json(status: number, body: unknown): HttpResponse {
  return HttpResponse.json(body, { status });
}

function useOrderBackend(
  state: OrderState,
  options?: {
    meta?: EntityMeta;
    /** Answer document shares with 403 (no `share` right, menu placeholder). */
    sharesForbidden?: boolean;
  },
): void {
  const meta = options?.meta ?? orderMeta();
  server.use(
    http.get(`/api/v1/meta/${ENTITY}`, () => HttpResponse.json(meta)),
    http.get(`/api/v1/meta/${ENTITY}/views/form`, () =>
      HttpResponse.json(orderFormView),
    ),
    http.get(`/api/v1/resource/${ENTITY}`, () =>
      HttpResponse.json({ items: state.records, next_cursor: null }),
    ),
    http.get(`/api/v1/resource/${ENTITY}/:id`, ({ params }) => {
      const found = state.records.find((record) => record["id"] === params["id"]);
      if (found === undefined) return json(404, { title: "not found" });
      return HttpResponse.json(found);
    }),
    http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ params, request }) => {
      const index = state.records.findIndex((record) => record["id"] === params["id"]);
      if (index === -1) return json(404, { title: "not found" });
      const body = (await request.json()) as Record<string, unknown>;
      const current = state.records[index] as Record<string, unknown>;
      if (body["version"] !== current["version"]) {
        return json(409, {
          title: "modified concurrently",
          details: { current_version: current["version"] },
        });
      }
      const next = { ...current, ...body, version: (current["version"] as number) + 1 };
      state.records[index] = next;
      return HttpResponse.json(next);
    }),
    http.post(`/api/v1/resource/${ENTITY}/:id/actions/:action`, async ({ params, request }) => {
      const action = String(params["action"]);
      const key = request.headers.get("Idempotency-Key");
      const body = (await request.json()) as Record<string, unknown>;
      // Log every attempt (including failed ones) so retry tests can
      // compare the Idempotency-Key across attempts of one operation.
      state.actions.push({ action, body, key });
      if (state.failNextAction !== undefined) {
        const failure = state.failNextAction;
        state.failNextAction = undefined;
        if (failure === "network") return HttpResponse.error();
        return json(failure.status, failure.body);
      }
      const record = state.records.find((item) => item["id"] === params["id"]);
      if (record === undefined) return json(404, { title: "not found" });
      if (body["version"] !== record["version"]) {
        return json(409, {
          title: "modified concurrently",
          details: { current_version: record["version"] },
        });
      }
      const status = record["docstatus"] as number;
      if (action === "submit") {
        if (status !== 0) {
          return json(400, {
            title: "only drafts can be submitted",
            errors: [{ field: "docstatus", message: "only drafts can be submitted" }],
          });
        }
        Object.assign(record, { docstatus: 1, version: (record["version"] as number) + 1 });
        return HttpResponse.json(record);
      }
      if (action === "cancel") {
        if (status !== 1) {
          return json(400, {
            title: "only submitted documents can be cancelled",
            errors: [{ field: "docstatus", message: "only submitted documents can be cancelled" }],
          });
        }
        Object.assign(record, { docstatus: 2, version: (record["version"] as number) + 1 });
        return HttpResponse.json(record);
      }
      if (action === "amend") {
        if (status !== 2) {
          return json(400, {
            title: "only cancelled documents can be amended",
            errors: [{ field: "docstatus", message: "only cancelled documents can be amended" }],
          });
        }
        const amended = {
          ...record,
          id: "rec-amended",
          name: `${record["name"]}-1`,
          docstatus: 0,
          version: 1,
        };
        state.records.push(amended);
        return HttpResponse.json(amended);
      }
      const workflow = meta.workflow;
      const transition = workflow?.transitions.find((item) => item.name === action);
      if (transition === undefined) return json(404, { title: "unknown action" });
      Object.assign(record, {
        workflow_state: transition.to,
        version: (record["version"] as number) + 1,
      });
      return HttpResponse.json(record);
    }),
    http.post(`/api/v1/resource/${ENTITY}/:id/comments`, async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      state.comments.push(body);
      return HttpResponse.json({ id: "comment-1", ...body }, { status: 201 });
    }),
    http.get(`/api/v1/resource/${ENTITY}/:id/timeline`, () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    http.get(`/api/v1/resource/${ENTITY}/:id/comments`, () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    http.get(`/api/v1/resource/${ENTITY}/:id/mentionable`, () =>
      HttpResponse.json({ items: [] }),
    ),
    ...(options?.sharesForbidden === true
      ? [
          http.get("/api/v1/shares", () =>
            json(403, { title: `${ENTITY}: 'share' not allowed` }),
          ),
        ]
      : []),
  );
}

function freshState(docstatus: number, extra?: Record<string, unknown>): OrderState {
  return {
    records: [
      {
        id: "rec-1",
        name: "CUST-00001",
        customer_name: "Acme",
        phone: "555-0100",
        notes: "Leave at the door.",
        docstatus,
        version: 2,
        ...extra,
      },
    ],
    actions: [],
    comments: [],
  };
}

function ToastProbe() {
  const toasts = useUiStore((state) => state.toasts);
  return (
    <div data-testid="lifecycle-toasts">
      {toasts.map((toast) => (
        <p key={toast.id}>{toast.title}</p>
      ))}
    </div>
  );
}

/** Toasts announced for one action (scoped away from the aria-live region). */
async function findToast(text: string): Promise<HTMLElement> {
  const scope = await screen.findByTestId("lifecycle-toasts");
  return within(scope).findByText(text);
}

function renderForm(documentId: string | null) {
  return renderWithProviders(
    <>
      <FormView entity={ENTITY} documentId={documentId} />
      <ToastProbe />
    </>,
  );
}

describe("<FormView> document lifecycle", () => {
  it("shows the Draft badge and Submit for a submittable draft", async () => {
    useOrderBackend(freshState(0), { sharesForbidden: true });
    renderForm("rec-1");

    expect(await screen.findByText("Draft")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Submit" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Amend" })).not.toBeInTheDocument();
  });

  it("shows no lifecycle action for a non-submittable entity", async () => {
    const state = freshState(0);
    useOrderBackend(state, {
      meta: orderMeta({ is_submittable: false }),
      sharesForbidden: true,
    });
    const user = userEvent.setup();
    renderForm("rec-1");

    await screen.findByLabelText(/Customer name/);
    expect(screen.queryByTitle("Document state: Draft")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Amend" })).not.toBeInTheDocument();
    // With no allowed action the More menu keeps its placeholder.
    await user.click(screen.getByRole("button", { name: "More actions" }));
    expect(await screen.findByText("No additional actions")).toBeInTheDocument();
  });

  it("hides lifecycle actions for a new document", async () => {
    useOrderBackend(freshState(0));
    renderForm(null);

    await screen.findByLabelText(/Customer name/);
    expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
  });

  it("submits a draft after confirmation and refreshes the badge", async () => {
    const state = freshState(0);
    useOrderBackend(state, { sharesForbidden: true });
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    expect(await screen.findByText("Submit CUST-00001?")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Submit", exact: true }));
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(await findToast("Submitted.")).toBeInTheDocument();
  });

  it("sends the loaded version with an Idempotency-Key", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit", exact: true }));
    await screen.findByText("Submitted");

    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    expect(state.actions[0]?.action).toBe("submit");
    expect(state.actions[0]?.body["version"]).toBe(2);
    expect(typeof state.actions[0]?.key).toBe("string");
    expect(state.actions[0]?.key).not.toBe("");
  });

  it("saves unsaved changes first, then submits as one step", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    const phone = (await screen.findByLabelText(/Phone/)) as HTMLInputElement;
    await user.clear(phone);
    await user.type(phone, "555-0200");
    await user.click(screen.getByRole("button", { name: "Submit" }));
    // The dialog names the save-then-submit step explicitly.
    expect(await screen.findByText(/will be saved first/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Submit", exact: true }));
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    // The submit carries the version the save just wrote.
    expect(state.actions[0]?.body["version"]).toBe(3);
    expect(state.records[0]?.["phone"]).toBe("555-0200");
  });

  it("cancels a submitted document with an optional reason stored as a comment", async () => {
    const state = freshState(1);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    expect(await screen.findByText("Submitted")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText("Cancel CUST-00001?")).toBeInTheDocument();

    await user.type(screen.getByLabelText(/Reason/), "Duplicate order");
    await user.click(screen.getByRole("button", { name: "Cancel document" }));
    expect(await screen.findByTitle("Document state: Cancelled")).toBeInTheDocument();
    expect(await findToast("Cancelled.")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.comments).toHaveLength(1);
    });
    expect(state.comments[0]?.["body"]).toBe("Duplicate order");
  });

  it("amends a cancelled document and opens the created draft", async () => {
    const state = freshState(2);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    expect(await screen.findByText("Cancelled")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Amend" }));
    expect(await screen.findByText("Amend CUST-00001?")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Create amendment" }));
    expect(await findToast("Amendment created.")).toBeInTheDocument();
    expect(screen.getByTestId("lifecycle-announcement")).toHaveTextContent(
      "Amendment created.",
    );
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    expect(state.actions[0]?.action).toBe("amend");
    const amended = state.records.find((record) => record["id"] === "rec-amended");
    expect(amended?.["name"]).toBe("CUST-00001-1");
    expect(amended?.["docstatus"]).toBe(0);
  });

  it("renders submitted documents read-only except allow_on_submit fields", async () => {
    useOrderBackend(freshState(1));
    renderForm("rec-1");

    await screen.findByTitle("Document state: Submitted");
    expect(screen.getByRole("textbox", { name: "Customer name" })).toBeDisabled();
    expect(screen.getByRole("textbox", { name: "Phone" })).toBeEnabled();
    expect(screen.getByRole("textbox", { name: "Notes" })).toBeDisabled();
    expect(screen.getAllByText(/only fields the metadata allows to change/).length).toBeGreaterThan(0);
    // Saving an allow_on_submit field still works.
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("renders cancelled documents fully read-only", async () => {
    useOrderBackend(freshState(2));
    renderForm("rec-1");

    await screen.findByTitle("Document state: Cancelled");
    expect(screen.getByRole("textbox", { name: "Customer name" })).toBeDisabled();
    expect(screen.getByRole("textbox", { name: "Phone" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getAllByText(/this document is read-only/).length).toBeGreaterThan(0);
  });

  it("shows the reload prompt on a stale version and changes nothing", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    // Someone else saves first: the submit now carries a stale version.
    (state.records[0] as Record<string, unknown>)["version"] = 9;
    await user.click(await screen.findByRole("button", { name: "Submit", exact: true }));

    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();
    // The badge never goes stale: still a draft, nothing submitted.
    expect(screen.getByText("Draft")).toBeInTheDocument();
    expect(screen.queryByText("Submitted.")).not.toBeInTheDocument();
    expect(state.actions).toHaveLength(1);
  });

  it("maps a 400 onto the form and shows the server message", async () => {
    const state = freshState(0);
    state.failNextAction = {
      status: 400,
      body: {
        title: "Phone is too short.",
        errors: [{ field: "phone", message: "Too short." }],
      },
    };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit", exact: true }));

    expect(await screen.findByText("Too short.")).toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
  });

  it("retries a network failure with the same Idempotency-Key", async () => {
    const state = freshState(0);
    state.failNextAction = "network";
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit", exact: true }));

    expect(await screen.findByText(/did not reach the server/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Submitted")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.actions).toHaveLength(2);
    });
    // The retry replays the same operation: identical keys.
    expect(state.actions[0]?.key).not.toBeNull();
    expect(state.actions[1]?.key).toBe(state.actions[0]?.key);
  });

  it("ignores double clicks on the confirm button", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    const confirm = await screen.findByRole("button", { name: "Submit", exact: true });
    await user.click(confirm);
    await user.click(confirm);

    expect(await screen.findByText("Submitted")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.actions.length).toBeGreaterThan(0);
    });
    // One logical action, however many clicks landed.
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
    });
    expect(state.actions).toHaveLength(1);
  });

  it("shows the amended-from link when set", async () => {
    useOrderBackend(freshState(0, { amended_from: { id: "rec-0", name: "CUST-00001" } }));
    renderForm("rec-1");

    const link = await screen.findByRole("link", { name: "Amended from CUST-00001" });
    expect(link).toHaveAttribute("href", "/app/test.Order/rec-0");
  });

  it("surfaces a 403 without changing the document", async () => {
    const state = freshState(0);
    state.failNextAction = { status: 403, body: { title: "'submit' not allowed" } };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit", exact: true }));

    expect(await screen.findByText(/not allowed/)).toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
  });

  it("has no axe violations with the submit dialog open", async () => {
    useOrderBackend(freshState(0));
    renderForm("rec-1");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await screen.findByText("Submit CUST-00001?");
    const results = await axe(document.body);
    expect(results.violations).toEqual([]);
  });
});

describe("lifecycle helpers", () => {
  it("reads docstatus and the amended-from marker", () => {
    expect(docStatusOf(undefined)).toBeNull();
    expect(docStatusOf({})).toBeNull();
    expect(docStatusOf({ docstatus: 0 })).toBe(0);
    expect(docStatusOf({ docstatus: 1 })).toBe(1);
    expect(docStatusOf({ docstatus: 2 })).toBe(2);
    expect(docStatusOf({ docstatus: 7 })).toBeNull();
    expect(amendedFromOf(undefined)).toBeNull();
    expect(amendedFromOf("")).toBeNull();
    expect(amendedFromOf("CUST-00001")).toEqual({ name: "CUST-00001" });
    expect(amendedFromOf({ id: "rec-0", name: "CUST-00001" })).toEqual({
      id: "rec-0",
      name: "CUST-00001",
    });
    expect(amendedFromOf({ name: 42 })).toBeNull();
  });
});

describe("<FormView> lifecycle with workflow", () => {
  const WORKFLOW_META = orderMeta({
    workflow: {
      workflow: "Order Approval",
      entity: ENTITY,
      state_field: "workflow_state",
      initial_state: "Draft",
      states: [
        { name: "Draft", docstatus: 0, edit_roles: ["Sales User"] },
        { name: "Pending Approval", docstatus: 0, edit_roles: [] },
      ],
      transitions: [
        {
          name: "Send for Approval",
          from: "Draft",
          to: "Pending Approval",
          roles: ["Sales User"],
        },
      ],
    },
  });

  it("shows transitions next to lifecycle actions and reloads on conflict", async () => {
    const state = freshState(0, { workflow_state: "Draft" });
    state.failNextAction = {
      status: 409,
      body: { title: "modified concurrently", details: { current_version: 2 } },
    };
    useOrderBackend(state, { meta: WORKFLOW_META });
    const user = userEvent.setup();
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales User"],
    });

    // Lifecycle and workflow actions sit side by side.
    expect(await screen.findByRole("button", { name: "Submit" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send for Approval" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Send for Approval" }));
    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();
    expect(screen.getByTitle("Document state: Draft")).toBeInTheDocument();
  });

  it("shows no transition without the role", async () => {
    const state = freshState(0, { workflow_state: "Draft" });
    useOrderBackend(state, { meta: WORKFLOW_META });
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: [],
    });

    expect(await screen.findByRole("button", { name: "Submit" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send for Approval" })).not.toBeInTheDocument();
  });
});
