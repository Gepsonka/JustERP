import { useSessionStore, type EntityMeta, type WorkflowDefinition } from "@justerp/engine";
import { screen, waitFor } from "@testing-library/react";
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

function useBackend(state = "Draft", meta: EntityMeta = META) {
  /** Saves and actions, in the order the server got them. */
  const calls: string[] = [];
  const records = customerRecords.map((record, index) =>
    index === 0 ? { ...record, workflow_state: state, version: 3 } : record,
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
    http.patch(`/api/v1/resource/${ENTITY}/:id`, async ({ params, request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      const record = records.find((item) => item.id === params.id) as Record<string, unknown>;
      calls.push("save");
      if (body.email === "refused@example.com") {
        return HttpResponse.json({ title: "Only the owner may edit" }, { status: 403 });
      }
      Object.assign(record, body, { version: (record.version as number) + 1 });
      return HttpResponse.json(record);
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
      calls.push(String(action));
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
  return { records, calls };
}

function renderForm(documentId: string) {
  return renderWithProviders(<FormView entity={ENTITY} documentId={documentId} />);
}

describe("<FormView> workflow transitions", () => {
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

  it("saves unsaved changes before a step", async () => {
    const { records, calls } = useBackend("Draft");
    const user = userEvent.setup();
    renderForm("rec-1");
    signInAs("Sales User");

    const email = await screen.findByLabelText("Email");
    await user.clear(email);
    await user.type(email, "new@example.com");
    await user.click(await screen.findByRole("button", { name: "Submit for Approval" }));

    await waitFor(() => expect(calls).toEqual(["save", "Submit for Approval"]));
    expect(records[0]).toMatchObject({
      email: "new@example.com",
      workflow_state: "Pending Approval",
    });
    expect(await screen.findByLabelText("Email")).toHaveValue("new@example.com");
  });

  it("does not take the step when the changes cannot be saved, and keeps them", async () => {
    const { records, calls } = useBackend("Draft");
    const user = userEvent.setup();
    renderForm("rec-1");
    signInAs("Sales User");

    const name = await screen.findByLabelText(/Customer name/);
    await user.clear(name);
    await user.click(await screen.findByRole("button", { name: "Submit for Approval" }));
    expect(calls).toEqual([]);
    await user.type(name, "Acme");

    const email = screen.getByLabelText("Email");
    await user.clear(email);
    await user.type(email, "refused@example.com");
    await user.click(screen.getByRole("button", { name: "Submit for Approval" }));
    expect(await screen.findByText("Only the owner may edit")).toBeInTheDocument();
    expect(calls).toEqual(["save"]);
    expect(email).toHaveValue("refused@example.com");
    expect(records[0]).toMatchObject({ workflow_state: "Draft" });
  });
});
