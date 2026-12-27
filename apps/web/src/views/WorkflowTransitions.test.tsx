import { useSessionStore, type EntityMeta, type WorkflowDefinition } from "@justerp/engine";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import {
  customerFormView,
  customerListView,
  customerMeta,
  customerRecords,
} from "../test/fixtures.js";
import { fakeBackend } from "../test/msw/handlers.js";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { FormView } from "./FormView.js";

const ENTITY = "test.Customer";

const WORKFLOW: WorkflowDefinition = {
  workflow: "Customer Approval",
  entity: ENTITY,
  state_field: "workflow_state",
  initial_state: "Draft",
  states: [
    { name: "Draft", docstatus: 0, edit_roles: ["Sales User", "Sales Manager"] },
    {
      name: "Pending Approval",
      docstatus: 0,
      edit_roles: [],
      read_only: ["notes"],
      style: "info",
    },
    { name: "Approved", docstatus: 1, style: "success" },
  ],
  transitions: [
    {
      name: "Submit for Approval",
      from: "Draft",
      to: "Pending Approval",
      roles: ["Sales User", "Sales Manager"],
    },
    {
      name: "Approve",
      from: "Pending Approval",
      to: "Approved",
      roles: ["Sales Manager"],
    },
    {
      name: "Reject",
      from: "Pending Approval",
      to: "Draft",
      roles: ["Sales Manager"],
      require_comment: true,
    },
  ],
};

const META: EntityMeta = { ...customerMeta, workflow: WORKFLOW };

function signInAs(role: string): void {
  // renderWithProviders signs in without roles; grant them afterwards.
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
    roles: [role],
  });
}

function useBackend(state = "Draft", meta: EntityMeta = META, docstatus = 0) {
  const records = customerRecords.map((record, index) =>
    index === 0 ? { ...record, workflow_state: state, docstatus, version: 3 } : record,
  );
  server.use(
    // Live-record overrides first: msw matches in order, and the fake
    // backend copies `records`, so its GET would otherwise stay stale
    // while the transition handler mutates this array.
    http.get(`/api/v1/resource/${ENTITY}/:id`, ({ params }) => {
      const found = records.find((record) => record.id === params.id);
      if (found === undefined) {
        return HttpResponse.json({ title: "not found" }, { status: 404 });
      }
      return HttpResponse.json(found);
    }),
    ...fakeBackend(ENTITY, {
      meta,
      formView: customerFormView,
      listView: customerListView,
      records,
    }),
    http.post(`/api/v1/resource/${ENTITY}/:id/actions/:action`, async ({ params, request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      const action = params.action;
      const record = records.find((item) => item.id === params.id);
      if (record === undefined) {
        return HttpResponse.json({ title: "not found" }, { status: 404 });
      }
      if (body.version !== record.version) {
        return HttpResponse.json(
          { title: "modified concurrently", details: { current_version: record.version } },
          { status: 409 },
        );
      }
      const transition = WORKFLOW.transitions.find((item) => item.name === action);
      if (transition === undefined) {
        return HttpResponse.json({ title: "unknown action" }, { status: 404 });
      }
      if (transition.require_comment === true && body.comment === undefined) {
        return HttpResponse.json(
          { title: "needs a comment", errors: [{ field: "comment", message: "required" }] },
          { status: 400 },
        );
      }
      Object.assign(record, {
        workflow_state: transition.to,
        version: (record.version as number) + 1,
      });
      return HttpResponse.json(record);
    }),
  );
}

function renderForm(documentId: string) {
  return renderWithProviders(<FormView entity={ENTITY} documentId={documentId} />);
}

describe("<FormView> workflow transitions", () => {
  it.each([
    ["the layout does not show", "credit_limit_cents"],
    ["the layout shows", "customer_name"],
    ["nobody knows", "gone"],
  ])("says why a step was refused for a field that %s", async (_which, field) => {
    const hidden = { ...customerMeta.fields[0], name: "credit_limit_cents", label: "Limit" };
    useBackend("Draft", { ...META, fields: [...META.fields, hidden] as EntityMeta["fields"] });
    server.use(
      http.post(`/api/v1/resource/${ENTITY}/:id/actions/:action`, () =>
        HttpResponse.json(
          {
            title: "Invalid request",
            detail: "The limit is missing. Save the customer again.",
            errors: [{ field, message: "is outdated" }],
          },
          { status: 400 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderForm("rec-1");
    signInAs("Sales User");
    await user.click(await screen.findByRole("button", { name: "Submit for Approval" }));
    expect(await screen.findByText(/The limit is missing. Save the customer again/)).toBeVisible();
    // The form's own text for a field that is not on the page would say less.
    expect(screen.queryByText(/not shown here/)).not.toBeInTheDocument();
  });

  it("names the field when the server only calls its value invalid", async () => {
    useBackend("Draft");
    server.use(
      http.post(`/api/v1/resource/${ENTITY}/:id/actions/:action`, () =>
        HttpResponse.json(
          {
            title: "Invalid request",
            detail: "This value is not valid.",
            errors: [{ field: "notes", message: "This value is not valid." }],
          },
          { status: 400 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderForm("rec-1");
    signInAs("Sales User");
    await user.click(await screen.findByRole("button", { name: "Submit for Approval" }));
    expect(await screen.findByText("Notes: This value is not valid.")).toBeVisible();
  });

  it("shows only the caller's transitions and runs one", async () => {
    useBackend("Draft");
    const user = userEvent.setup();
    renderForm("rec-1");
    // renderWithProviders signs in without roles; grant them afterwards.
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales User"],
    });

    // Sales User sees Submit but not the manager-only Approve.
    expect(await screen.findByRole("button", { name: "Submit for Approval" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Submit for Approval" }));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Submit for Approval" })).not.toBeInTheDocument();
    });
  });

  it("opens a comment dialog for require_comment transitions", async () => {
    useBackend("Pending Approval");
    const user = userEvent.setup();
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales Manager"],
    });

    await user.click(await screen.findByRole("button", { name: "Reject" }));
    expect(await screen.findByLabelText("Comment")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Comment"), "Too risky");
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Reject" })).not.toBeInTheDocument();
    });
  });

  it("asks for the comment in the user's language", async () => {
    useBackend("Pending Approval");
    const user = userEvent.setup();
    renderWithProviders(<FormView entity={ENTITY} documentId="rec-1" />, { language: "hu" });
    signInAs("Sales Manager");
    await user.click(await screen.findByRole("button", { name: "Reject" }));
    const dialog = await screen.findByRole("dialog", { name: "Megjegyzés ehhez: Reject" });
    expect(dialog).toHaveTextContent("Ehhez a lépéshez megjegyzés szükséges");
    expect(within(dialog).getByLabelText("Megjegyzés")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Mégse" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Megerősítés" })).toBeDisabled();
  });

  it("locks state read-only fields with the reason", async () => {
    useBackend("Pending Approval");
    renderForm("rec-1");
    useSessionStore.getState().setSession({
      tenantId: "tenant-1",
      userId: "user-1",
      email: "test@example.com",
      accessToken: "test-token",
      roles: ["Sales Manager"],
    });

    expect(await screen.findByText("Read-only in Pending Approval.")).toBeInTheDocument();
    expect(await screen.findByText("Pending Approval")).toBeInTheDocument();
  });

  it("closes every field where the person may not edit, and says why once", async () => {
    useBackend("Draft");
    renderForm("rec-1");
    signInAs("Reader");

    expect(
      await screen.findByText(
        "Read-only in Draft. Only these roles can change it: Sales User, Sales Manager.",
      ),
    ).toBeInTheDocument();
    const inputs = screen
      .getAllByRole("textbox")
      .filter((box) => screen.queryByRole("textbox", { name: /comment/ }) !== box);
    expect(inputs.length).toBeGreaterThan(1);
    for (const input of inputs) expect(input).toHaveAttribute("readonly");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("locks only the fields the state names where the person may edit", async () => {
    const states = WORKFLOW.states.map((state) =>
      state.name === "Pending Approval" ? { ...state, edit_roles: null } : state,
    );
    useBackend("Pending Approval", { ...META, workflow: { ...WORKFLOW, states } });
    renderForm("rec-1");
    signInAs("Sales User");

    // Beside the field, because the rest of the form is open.
    expect(await screen.findByText("Read-only in Pending Approval.")).toBeInTheDocument();
    expect(screen.queryByTestId("form-lock-reason")).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Notes" })).toHaveAttribute("readonly");
    expect(screen.getByRole("textbox", { name: "Customer name" })).not.toHaveAttribute("readonly");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("names states, steps and roles in the user's language, and sends their names", async () => {
    const texts: Record<string, string> = {
      Draft: "Piszkozat",
      "Pending Approval": "Jóváhagyásra vár",
      "Submit for Approval": "Beküldés jóváhagyásra",
      Reject: "Elutasítás",
    };
    const labelled = <T extends { name: string }>(item: T): T =>
      item.name in texts ? { ...item, label: texts[item.name] } : item;
    const workflow = {
      ...WORKFLOW,
      states: WORKFLOW.states.map((state) =>
        labelled(
          state.name === "Pending Approval"
            ? { ...state, edit_roles: ["Tenant Admin", "Head of Milk"] }
            : state,
        ),
      ),
      transitions: WORKFLOW.transitions.map(labelled),
    };
    const history = {
      id: "t1",
      kind: "updated",
      action: "update",
      actor: { id: null },
      at: "2026-03-01T10:00:00Z",
      changes: [{ field: "workflow_state", label: "State", old: "Draft", new: "Pending Approval" }],
    };
    useBackend("Draft", { ...META, workflow });
    server.use(
      http.get(`/api/v1/resource/${ENTITY}/:id/timeline`, () =>
        HttpResponse.json({ items: [history], next_cursor: null }),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders(<FormView entity={ENTITY} documentId="rec-1" />, { language: "hu" });
    signInAs("Sales Manager");

    expect(await screen.findByTitle("Status: Piszkozat")).toHaveTextContent("Piszkozat");
    expect(await screen.findByText("Állapot:")).toBeInTheDocument();
    expect(screen.queryByText("Pending Approval")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Beküldés jóváhagyásra" }));
    expect(await screen.findByRole("button", { name: "Elutasítás" })).toBeInTheDocument();
    // A role that the company added stays as typed.
    expect(await screen.findByTestId("form-lock-reason")).toHaveTextContent(
      "„Jóváhagyásra vár” állapotban csak olvasható. Csak ezek a szerepkörök módosíthatják: Bérlői adminisztrátor, Head of Milk.",
    );
  });

  it("offers no step while the workflow is invalid, and says why", async () => {
    const problem = "state 'Draft' locks unknown field 'x_gone'";
    useBackend("Draft", { ...META, is_submittable: true, workflow_problem: problem });
    renderForm("rec-1");
    signInAs("Sales User");

    expect(await screen.findByRole("alert")).toHaveTextContent(problem);
    for (const name of ["Submit for Approval", "Submit", "Cancel"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it.each([null, "state 'Draft' locks unknown field 'x_gone'"])(
    "cancels an approved document only under a valid workflow (%s)",
    async (problem) => {
      useBackend("Approved", { ...META, is_submittable: true, workflow_problem: problem }, 1);
      renderForm("rec-1");
      signInAs("Sales Manager");

      expect(await screen.findByText("Approved")).toBeInTheDocument();
      if (problem === null) {
        expect(await screen.findByRole("button", { name: "Cancel" })).toBeInTheDocument();
      } else {
        expect(await screen.findByRole("alert")).toHaveTextContent(problem);
        expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
      }
    },
  );
});
