import { useSessionStore, type CompiledView, type EntityMeta, useUiStore } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { useLocation } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { axe } from "vitest-axe";
import { useDocumentList } from "../engine/metadata.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";
import { docStatusOf } from "./useDocumentActions.js";

const ENTITY = "test.Order";
const OTHER = "test.Other";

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
    caller_rights: { create: true, write: true, delete: true, submit: true, cancel: true },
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
  patches: unknown[];
  posts: unknown[];
  gets: { detail: number; timeline: number; comments: number; other: number };
  /** Fail the next action once: an HTTP failure or a network error. */
  failNextAction?: { status: number; body: Record<string, unknown> } | "network";
  /** Delay every action response (double-click guard tests). */
  delayActionMs?: number;
  /** Fail the next PATCH once (aborted-submit tests). */
  failNextPatch?: { status: number; body: Record<string, unknown> };
  /** Delay every PATCH response (pending-Save tests). */
  delayPatchMs?: number;
}

function json(status: number, body: Record<string, unknown>) {
  return HttpResponse.json(body, { status });
}

function useOrderBackend(
  state: OrderState,
  options?: {
    meta?: EntityMeta;
  },
): void {
  const meta = options?.meta ?? orderMeta();
  server.use(
    http.get(`/api/v1/meta/${ENTITY}`, () => HttpResponse.json(meta)),
    http.get(`/api/v1/meta/${ENTITY}/views/form`, () => HttpResponse.json(orderFormView)),
    http.get(`/api/v1/resource/${ENTITY}`, () =>
      HttpResponse.json({ items: state.records, next_cursor: null }),
    ),
    http.get(`/api/v1/resource/${OTHER}`, () => {
      state.gets.other += 1;
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
    http.get(`/api/v1/resource/${ENTITY}/:id`, ({ params }) => {
      state.gets.detail += 1;
      const found = state.records.find((record) => record.id === params.id);
      if (found === undefined) return json(404, { title: "not found" });
      return HttpResponse.json(found);
    }),
    http.post(`/api/v1/resource/${ENTITY}`, async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      state.posts.push(body);
      if (state.delayPatchMs !== undefined) await delay(state.delayPatchMs);
      const created = { ...body, id: "rec-new", name: "CUST-00009", version: 1 };
      state.records.push(created);
      return HttpResponse.json(created, { status: 201 });
    }),
    http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ params, request }) => {
      if (state.failNextPatch !== undefined) {
        const failure = state.failNextPatch;
        state.failNextPatch = undefined;
        return json(failure.status, failure.body);
      }
      const index = state.records.findIndex((record) => record.id === params.id);
      if (index === -1) return json(404, { title: "not found" });
      const body = (await request.json()) as Record<string, unknown>;
      state.patches.push(body);
      if (state.delayPatchMs !== undefined) await delay(state.delayPatchMs);
      const current = state.records[index] as Record<string, unknown>;
      if (body.version !== current.version) {
        return json(409, {
          title: "modified concurrently",
          details: { current_version: current.version },
        });
      }
      const next = { ...current, ...body, version: (current.version as number) + 1 };
      state.records[index] = next;
      return HttpResponse.json(next);
    }),
    http.post(`/api/v1/resource/${ENTITY}/:id/actions/:action`, async ({ params, request }) => {
      const action = String(params.action);
      const key = request.headers.get("Idempotency-Key");
      const body = (await request.json()) as Record<string, unknown>;
      // Log every attempt (including failed ones) so retry tests can
      // compare the Idempotency-Key across attempts of one operation.
      state.actions.push({ action, body, key });
      if (state.delayActionMs !== undefined) await delay(state.delayActionMs);
      if (state.failNextAction !== undefined) {
        const failure = state.failNextAction;
        state.failNextAction = undefined;
        if (failure === "network") return HttpResponse.error();
        return json(failure.status, failure.body);
      }
      const record = state.records.find((item) => item.id === params.id);
      if (record === undefined) return json(404, { title: "not found" });
      if (body.version !== record.version) {
        return json(409, {
          title: "modified concurrently",
          details: { current_version: record.version },
        });
      }
      const status = record.docstatus as number;
      if (action === "submit") {
        if (status !== 0) {
          return json(400, {
            title: "only drafts can be submitted",
            errors: [{ field: "docstatus", message: "only drafts can be submitted" }],
          });
        }
        Object.assign(record, { docstatus: 1, version: (record.version as number) + 1 });
        return HttpResponse.json(record);
      }
      if (action === "cancel") {
        if (status !== 1) {
          return json(400, {
            title: "only submitted documents can be cancelled",
            errors: [{ field: "docstatus", message: "only submitted documents can be cancelled" }],
          });
        }
        Object.assign(record, { docstatus: 2, version: (record.version as number) + 1 });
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
          name: `${String(record.name)}-1`,
          docstatus: 0,
          version: 1,
        };
        state.records.push(amended);
        return HttpResponse.json(amended);
      }
      const workflow = meta.workflow;
      const transition = workflow?.transitions.find((item) => item.name === action);
      if (transition === undefined) return json(404, { title: "unknown action" });
      if (transition.require_comment === true && body.comment === undefined) {
        return json(400, {
          title: "needs a comment",
          errors: [{ field: "comment", message: "required" }],
        });
      }
      Object.assign(record, {
        workflow_state: transition.to,
        version: (record.version as number) + 1,
      });
      return HttpResponse.json(record);
    }),
    http.post(`/api/v1/resource/${ENTITY}/:id/comments`, async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      state.comments.push(body);
      return HttpResponse.json({ id: "comment-1", ...body }, { status: 201 });
    }),
    http.get(`/api/v1/resource/${ENTITY}/:id/timeline`, () => {
      state.gets.timeline += 1;
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
    http.get(`/api/v1/resource/${ENTITY}/:id/comments`, () => {
      state.gets.comments += 1;
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
    http.get(`/api/v1/resource/${ENTITY}/:id/mentionable`, () => HttpResponse.json({ items: [] })),
    // No `share` right in the hermetic backend: the Share entry stays
    // hidden and no unhandled-request warning prints.
    http.get("/api/v1/shares", () => json(403, { title: `${ENTITY}: 'share' not allowed` })),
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
    patches: [],
    posts: [],
    gets: { detail: 0, timeline: 0, comments: 0, other: 0 },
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

function LocationProbe() {
  const location = useLocation();
  return <p data-testid="test-location">{location.pathname}</p>;
}

/** A mounted list query on another entity (linked-document cache probe). */
function OtherListProbe() {
  const list = useDocumentList(OTHER);
  return <p data-testid="other-count">{list.data?.items.length ?? "…"}</p>;
}

function renderForm(documentId: string | null, extra?: React.ReactNode) {
  return renderWithProviders(
    <>
      <FormView entity={ENTITY} documentId={documentId} />
      <LocationProbe />
      <ToastProbe />
      {extra}
    </>,
  );
}

describe("<FormView> document lifecycle", () => {
  it("shows the Draft badge and Submit for a submittable draft", async () => {
    useOrderBackend(freshState(0));
    renderForm("rec-1");

    expect(await screen.findByText("Draft")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Submit" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Amend" })).not.toBeInTheDocument();
  });

  it("shows no lifecycle action for a non-submittable entity", async () => {
    const state = freshState(0);
    useOrderBackend(state, { meta: orderMeta({ is_submittable: false }) });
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

  it("hides lifecycle actions without the matching caller right", async () => {
    useOrderBackend(freshState(0), {
      meta: orderMeta({
        caller_rights: { create: false, write: false, delete: false, submit: false, cancel: false },
      }),
    });
    renderForm("rec-1");

    await screen.findByLabelText(/Customer name/);
    expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
  });

  it("hides Cancel and Amend without their caller rights", async () => {
    useOrderBackend(freshState(1), {
      meta: orderMeta({
        caller_rights: { create: true, write: true, delete: true, submit: true, cancel: false },
      }),
    });
    renderForm("rec-1");

    await screen.findByTitle("Document state: Submitted");
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();

    useOrderBackend(freshState(2), {
      meta: orderMeta({
        caller_rights: { create: false, write: true, delete: true, submit: false, cancel: false },
      }),
    });
    renderForm("rec-1");
    await screen.findByTitle("Document state: Cancelled");
    expect(screen.queryByRole("button", { name: "Amend" })).not.toBeInTheDocument();
  });

  it("hides lifecycle actions for a new document", async () => {
    useOrderBackend(freshState(0));
    renderForm(null);

    await screen.findByLabelText(/Customer name/);
    expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
  });

  it("submits a draft after confirmation and keeps the announcement", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    expect(await screen.findByText("Submit CUST-00001?")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Submit" }));
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    expect(await findToast("Submitted.")).toBeInTheDocument();
    // The announcement survives the version move (no keyed remount).
    expect(screen.getByTestId("lifecycle-announcement")).toHaveTextContent("Submitted.");
  });

  it("sends the loaded version with an Idempotency-Key", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await screen.findByText("Submitted");

    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    expect(state.actions[0]?.action).toBe("submit");
    expect(state.actions[0]?.body.version).toBe(2);
    expect(typeof state.actions[0]?.key).toBe("string");
    expect(state.actions[0]?.key).not.toBe("");
  });

  it("saves unsaved changes first, then submits as one step", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    const phone = await screen.findByLabelText<HTMLInputElement>(/Phone/);
    await user.clear(phone);
    await user.type(phone, "555-0200");
    await user.click(screen.getByRole("button", { name: "Submit" }));
    // The dialog names the save-then-submit step explicitly.
    expect(await screen.findByText(/will be saved first/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Submit" }));
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    // The submit carries the version the save just wrote.
    expect(state.actions[0]?.body.version).toBe(3);
    expect(state.records[0]?.phone).toBe("555-0200");
  });

  it("aborts the submit when the save fails", async () => {
    const state = freshState(0);
    state.failNextPatch = {
      status: 400,
      body: { title: "bad phone", errors: [{ field: "phone", message: "Nope." }] },
    };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    const phone = await screen.findByLabelText<HTMLInputElement>(/Phone/);
    await user.clear(phone);
    await user.type(phone, "555-0200");
    await user.click(screen.getByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(await screen.findByText("Nope.")).toBeInTheDocument();
    expect(state.actions).toHaveLength(0);
    expect(screen.getByTitle("Document state: Draft")).toBeInTheDocument();
  });

  it("disables Submit while the form has validation errors", async () => {
    useOrderBackend(freshState(0));
    const user = userEvent.setup();
    renderForm("rec-1");

    // Empty the required name and attempt a save so errors land on the form.
    await user.clear(await screen.findByLabelText(/Customer name/));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/is required/i)).toBeInTheDocument();

    const submit = screen.getByRole("button", { name: "Submit" });
    expect(submit).toBeDisabled();
    expect(submit).toHaveAttribute("aria-describedby", "lifecycle-submit-reason");
    expect(screen.getByText("Fix the highlighted fields before submitting.")).toBeInTheDocument();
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
    expect(screen.getByTestId("lifecycle-announcement")).toHaveTextContent("Cancelled.");
    await waitFor(() => {
      expect(state.comments).toHaveLength(1);
    });
    expect(state.comments[0]?.body).toBe("Duplicate order");
  });

  it("saves an allowed edit before cancelling", async () => {
    const state = freshState(1);
    const version = Number(state.records[0]?.version);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");
    await user.type(await screen.findByLabelText("Phone"), "9");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByText(/Unsaved changes will be saved first/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel document" }));

    await waitFor(() => expect(state.actions).toHaveLength(1));
    expect(state.patches).toHaveLength(1);
    expect(state.actions[0]?.body.version).toBe(version + 1);
  });

  it("posts no comment for an empty cancel reason", async () => {
    const state = freshState(1);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    await user.type(screen.getByLabelText(/Reason/), "   ");
    await user.click(screen.getByRole("button", { name: "Cancel document" }));
    expect(await screen.findByTitle("Document state: Cancelled")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    expect(state.comments).toHaveLength(0);
  });

  it("warns when the cancel reason comment fails after the cancel", async () => {
    const state = freshState(1);
    useOrderBackend(state);
    server.use(
      http.post(`/api/v1/resource/${ENTITY}/:id/comments`, () =>
        HttpResponse.json({ title: "boom" }, { status: 500 }),
      ),
    );
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    await user.type(screen.getByLabelText(/Reason/), "Duplicate order");
    await user.click(screen.getByRole("button", { name: "Cancel document" }));
    expect(await findToast("Cancelled, but the reason was not saved.")).toBeInTheDocument();
  });

  it("amends a cancelled document and navigates to the created draft", async () => {
    const state = freshState(2);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    expect(await screen.findByText("Cancelled")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Amend" }));
    expect(await screen.findByText("Amend CUST-00001?")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Create amendment" }));
    expect(await findToast("Amendment created.")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId("test-location")).toHaveTextContent("/app/test.Order/rec-amended");
    });
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    expect(state.actions[0]?.action).toBe("amend");
    const amended = state.records.find((record) => record.id === "rec-amended");
    expect(amended?.name).toBe("CUST-00001-1");
    expect(amended?.docstatus).toBe(0);
    // The cancelled original keeps its own form state (no Draft flip).
    expect(screen.getByTitle("Document state: Cancelled")).toBeInTheDocument();
  });

  it("renders submitted documents read-only except allow_on_submit fields", async () => {
    useOrderBackend(freshState(1));
    renderForm("rec-1");

    await screen.findByTitle("Document state: Submitted");
    expect(screen.getByRole("textbox", { name: "Customer name" })).toHaveAttribute("readonly");
    expect(screen.getByRole("textbox", { name: "Phone" })).not.toHaveAttribute("readonly");
    expect(screen.getByRole("textbox", { name: "Notes" })).toHaveAttribute("readonly");
    expect(screen.getAllByText(/only fields the metadata allows to change/).length).toBeGreaterThan(
      0,
    );
    // Saving an allow_on_submit field still works.
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("saves an open field although a locked one holds an old blank text", async () => {
    const state = freshState(1, { customer_name: "  " });
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    const phone = await screen.findByLabelText<HTMLInputElement>(/Phone/);
    await user.clear(phone);
    await user.type(phone, "555-0200");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(state.patches).toEqual([{ phone: "555-0200", version: 2 }]));
  });

  it("renders cancelled documents fully read-only", async () => {
    useOrderBackend(freshState(2));
    renderForm("rec-1");

    await screen.findByTitle("Document state: Cancelled");
    expect(screen.getByRole("textbox", { name: "Customer name" })).toHaveAttribute("readonly");
    expect(screen.getByRole("textbox", { name: "Phone" })).toHaveAttribute("readonly");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getAllByText(/this document is read-only/).length).toBeGreaterThan(0);
  });

  it("shows the reload prompt on a stale version and reloads", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    // Someone else saves first: the submit now carries a stale version.
    state.records[0]!.version = 9;
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();
    // The badge never goes stale: still a draft, nothing submitted.
    expect(screen.getByText("Draft")).toBeInTheDocument();
    expect(screen.queryByText("Submitted.")).not.toBeInTheDocument();
    expect(state.actions).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() => {
      expect(
        screen.queryByRole("alertdialog", { name: /changed by someone else/i }),
      ).not.toBeInTheDocument();
    });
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
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(await screen.findByText("Too short.")).toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
  });

  it("shows at the field what an action found empty", async () => {
    const state = freshState(0);
    state.failNextAction = {
      status: 422,
      body: {
        title: "Unprocessable",
        detail: "Must not be empty: Phone.",
        errors: [{ field: "phone", code: "required", message: "This field is required." }],
      },
    };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    await waitFor(() =>
      expect(screen.getByLabelText(/Phone/)).toHaveAccessibleDescription(/This field is required/),
    );
  });

  const STOCK = "inventory.StockLedgerEntry posting refused: qty balance would go negative";
  const PERIOD = "GL posting refused: posting date 2026-02-03 falls in a closed period";
  const REQUIRED = "Invalid document: bank is required";
  it.each([
    ["a stock refusal", STOCK, [["qty", "balance would go negative"]], STOCK],
    ["an accounting refusal", PERIOD, [["lines", PERIOD]], PERIOD],
    [
      "a reason the detail lacks",
      "Invalid document",
      [["bank", "is closed"]],
      "Invalid document bank: is closed",
    ],
    [
      "one text for two fields",
      REQUIRED,
      [
        ["bank", "is required"],
        ["branch", "is required"],
      ],
      `${REQUIRED} bank: is required branch: is required`,
    ],
  ])("puts the message together for %s", async (_case, detail, fields, shown) => {
    const state = freshState(0);
    const errors = fields.map(([field, message]) => ({ field, message }));
    state.failNextAction = { status: 400, body: { title: "Invalid request", detail, errors } };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(await screen.findByText(shown)).toBeInTheDocument();
  });

  it("maps a wrong-state 400 onto the form without changing it", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    // Someone else submits first: our submit lands on a submitted document.
    state.records[0]!.docstatus = 1;
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(await screen.findByText(/only drafts can be submitted/)).toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
    expect(state.actions).toHaveLength(1);
  });

  it.each([422, 500])("shows the server message without retry on %i", async (status) => {
    const state = freshState(0);
    state.failNextAction = { status, body: { title: `broken (${status})` } };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(await screen.findByText(`broken (${status})`)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
  });

  it("shows the not-found message without retry on 404", async () => {
    const state = freshState(0);
    state.failNextAction = { status: 404, body: { title: "gone" } };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    // 404s stay on the established client message (no existence leak).
    expect(await screen.findByText(/may be another tenant's record/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
  });

  it("retries a network failure with the same Idempotency-Key", async () => {
    const state = freshState(0);
    state.failNextAction = "network";
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(await screen.findByText(/not known whether this went through/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Submitted")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.actions).toHaveLength(2);
    });
    // The retry replays the same operation: identical keys.
    expect(state.actions[0]?.key).not.toBeNull();
    expect(state.actions[1]?.key).toBe(state.actions[0]?.key);
  });

  it("replays the whole confirmed submit on retry, with the saved version", async () => {
    const state = freshState(0);
    state.failNextAction = "network";
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    const phone = await screen.findByLabelText<HTMLInputElement>(/Phone/);
    await user.clear(phone);
    await user.type(phone, "555-0200");
    await user.click(screen.getByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    expect(await screen.findByText(/not known whether this went through/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => {
      expect(state.actions).toHaveLength(2);
    });
    // Both attempts carry the post-save version, and the key is identical.
    expect(state.actions[0]?.body.version).toBe(3);
    expect(state.actions[1]?.body.version).toBe(3);
    expect(state.actions[1]?.key).toBe(state.actions[0]?.key);
    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
  });

  it("replays the cancel reason on retry", async () => {
    const state = freshState(1);
    state.failNextAction = "network";
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    await user.type(screen.getByLabelText(/Reason/), "Duplicate order");
    await user.click(screen.getByRole("button", { name: "Cancel document" }));

    expect(await screen.findByText(/not known whether this went through/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTitle("Document state: Cancelled")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.comments).toHaveLength(1);
    });
    expect(state.comments[0]?.body).toBe("Duplicate order");
  });

  it("navigates to the amendment on amend retry", async () => {
    const state = freshState(2);
    state.failNextAction = "network";
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Amend" }));
    await user.click(await screen.findByRole("button", { name: "Create amendment" }));

    expect(await screen.findByText(/not known whether this went through/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => {
      expect(screen.getByTestId("test-location")).toHaveTextContent("/app/test.Order/rec-amended");
    });
  });

  it("ignores double clicks on the confirm button", async () => {
    const state = freshState(0);
    state.delayActionMs = 150;
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    const confirm = await screen.findByRole("button", { name: "Submit" });
    await user.dblClick(confirm);

    expect(await screen.findByTitle("Document state: Submitted")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    // One logical action, however many clicks landed.
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(state.actions).toHaveLength(1);
  });

  it("surfaces a 403 without changing the document", async () => {
    const state = freshState(0);
    state.failNextAction = { status: 403, body: { title: "'submit' not allowed" } };
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));

    const problem = await screen.findByText(/not allowed/);
    // The closing dialog must not take the focus back to its button.
    await waitFor(() => expect(problem.closest("[role=alert]")).toHaveFocus());
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(problem.closest("[role=alert]")).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
  });

  it("refreshes lists, timeline and comments with the action", async () => {
    const state = freshState(0);
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1", <OtherListProbe />);

    await screen.findByTestId("other-count");
    const before = { ...state.gets };
    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await screen.findByTitle("Document state: Submitted");

    // Detail, the other entity's list and the timeline refetch: the
    // badge and every linked-document cache stay fresh.
    await waitFor(() => {
      expect(state.gets.detail).toBeGreaterThan(before.detail);
      expect(state.gets.other).toBeGreaterThan(before.other);
      expect(state.gets.timeline).toBeGreaterThan(before.timeline);
    });
  });

  it("disables Save while the PATCH is pending and sends one update", async () => {
    const state = freshState(0);
    state.delayPatchMs = 200;
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm("rec-1");

    const phone = await screen.findByLabelText<HTMLInputElement>(/Phone/);
    await user.clear(phone);
    await user.type(phone, "555-0200");
    await user.click(screen.getByRole("button", { name: "Save" }));
    const save = screen.getByRole("button", { name: /Sav/ });
    expect(save).toBeDisabled();
    expect(save).toHaveTextContent("Saving…");
    await user.click(save);

    await waitFor(() => {
      expect(state.patches).toHaveLength(1);
    });
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(state.patches).toHaveLength(1);
  });

  it("sends exactly one create on a double click", async () => {
    const state = freshState(0);
    state.delayPatchMs = 200;
    useOrderBackend(state);
    const user = userEvent.setup();
    renderForm(null);

    await user.type(await screen.findByLabelText(/Customer name/), "Initech");
    await user.click(screen.getByRole("button", { name: "Save" }));
    const save = screen.getByRole("button", { name: /Sav/ });
    expect(save).toBeDisabled();
    await user.click(save);

    await waitFor(() => {
      expect(state.posts).toHaveLength(1);
    });
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(state.posts).toHaveLength(1);
  });

  it("restores focus to the opener when the dialog closes", async () => {
    useOrderBackend(freshState(0));
    const user = userEvent.setup();
    renderForm("rec-1");

    const submit = await screen.findByRole("button", { name: "Submit" });
    await user.click(submit);
    await screen.findByText("Submit CUST-00001?");
    await user.click(screen.getByRole("button", { name: "Back" }));

    expect(document.activeElement).toBe(submit);
  });

  it("moves focus to the status region after a successful action", async () => {
    useOrderBackend(freshState(0));
    const user = userEvent.setup();
    renderForm("rec-1");

    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await user.click(await screen.findByRole("button", { name: "Submit" }));
    await screen.findByTitle("Document state: Submitted");

    expect(document.activeElement).toHaveAttribute("id", "form-document-status");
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
  it("reads docstatus", () => {
    expect(docStatusOf(undefined)).toBeNull();
    expect(docStatusOf({})).toBeNull();
    expect(docStatusOf({ docstatus: 0 })).toBe(0);
    expect(docStatusOf({ docstatus: 1 })).toBe(1);
    expect(docStatusOf({ docstatus: 2 })).toBe(2);
    expect(docStatusOf({ docstatus: 7 })).toBeNull();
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
        {
          name: "Reject Back",
          from: "Pending Approval",
          to: "Draft",
          roles: ["Sales Manager"],
          require_comment: true,
        },
      ],
    },
  });

  it.each([
    { cancels: true, plain: false },
    { cancels: false, plain: true },
  ])("offers one Cancel on a submitted document (workflow cancels: $cancels)", async (kind) => {
    const base = WORKFLOW_META.workflow;
    if (base == null) throw new Error("the fixture has a workflow");
    const workflow = {
      ...base,
      states: [
        ...base.states,
        { name: "Approved", docstatus: 1 as const },
        ...(kind.cancels ? [{ name: "Void", docstatus: 2 as const }] : []),
      ],
      transitions: [
        ...base.transitions,
        { name: "Approve", from: "Pending Approval", to: "Approved", roles: ["Sales Manager"] },
        ...(kind.cancels
          ? [{ name: "Void it", from: "Approved", to: "Void", roles: ["Sales User"] }]
          : []),
      ],
    };
    useOrderBackend(freshState(1, { workflow_state: "Approved" }), {
      meta: { ...WORKFLOW_META, workflow },
    });
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales User"],
    });

    expect(
      await screen.findByRole("button", { name: kind.plain ? "Cancel" : "Void it" }),
    ).toBeInTheDocument();
    expect(screen.queryAllByRole("button", { name: "Cancel" })).toHaveLength(kind.plain ? 1 : 0);
  });

  it("shows a draft in a removed state as being in the initial state", async () => {
    const base = WORKFLOW_META.workflow;
    if (base == null) throw new Error("the fixture has a workflow");
    // Nobody edits the first state, so the lock shows which state applies.
    const states = base.states.map((state) =>
      state.name === base.initial_state ? { ...state, edit_roles: [] } : state,
    );
    useOrderBackend(freshState(0, { workflow_state: "Gone" }), {
      meta: { ...WORKFLOW_META, workflow: { ...base, states } },
    });
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales User"],
    });

    expect(await screen.findByRole("button", { name: "Send for Approval" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toHaveAttribute(
      "title",
      "Read-only in Draft.",
    );
    expect(screen.queryByText("Gone")).not.toBeInTheDocument();
  });

  it("shows the transitions instead of Submit and reloads on conflict", async () => {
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

    // The server would refuse the plain Submit, so the form has none.
    expect(await screen.findByRole("button", { name: "Send for Approval" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Send for Approval" }));
    expect(
      await screen.findByRole("alertdialog", { name: /changed by someone else/i }),
    ).toBeInTheDocument();
    expect(screen.getByTitle("Document state: Draft")).toBeInTheDocument();
  });

  it("runs a workflow transition and refreshes the state", async () => {
    const state = freshState(0, { workflow_state: "Draft" });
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

    await user.click(await screen.findByRole("button", { name: "Send for Approval" }));
    expect(await findToast("Send for Approval done.")).toBeInTheDocument();
    expect(state.actions).toHaveLength(1);
    expect(state.actions[0]?.body.version).toBe(2);
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Send for Approval" })).not.toBeInTheDocument();
    });
  });

  it("posts the comment for a require_comment transition", async () => {
    const state = freshState(0, { workflow_state: "Pending Approval" });
    useOrderBackend(state, { meta: WORKFLOW_META });
    const user = userEvent.setup();
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales Manager"],
    });

    await user.click(await screen.findByRole("button", { name: "Reject Back" }));
    await user.type(await screen.findByLabelText("Comment"), "Too risky");
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    expect(state.actions[0]?.body.comment).toBe("Too risky");
    expect(await findToast("Reject Back done.")).toBeInTheDocument();
  });

  it("sends exactly one transition on double click", async () => {
    const state = freshState(0, { workflow_state: "Draft" });
    state.delayActionMs = 150;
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

    await user.dblClick(await screen.findByRole("button", { name: "Send for Approval" }));
    await waitFor(() => {
      expect(state.actions).toHaveLength(1);
    });
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(state.actions).toHaveLength(1);
  });

  it("offers neither a transition nor Submit without the role", async () => {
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

    // The submit right alone does nothing under a workflow.
    expect(await screen.findByTitle("Document state: Draft")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send for Approval" })).not.toBeInTheDocument();
  });

  it("hides Submit without the submit right even with transition roles", async () => {
    const state = freshState(0, { workflow_state: "Draft" });
    useOrderBackend(state, {
      meta: orderMeta({
        caller_rights: { create: true, write: true, delete: true, submit: false, cancel: false },
        workflow: WORKFLOW_META.workflow,
      }),
    });
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales User"],
    });

    await screen.findByLabelText(/Customer name/);
    expect(screen.getByRole("button", { name: "Send for Approval" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Submit" })).not.toBeInTheDocument();
  });
});
