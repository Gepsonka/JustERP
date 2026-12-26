import { useSessionStore, type WorkflowDefinition, type WorkflowResponse } from "@justerp/engine";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { server } from "../test/msw/server.js";
import { renderWithProviders } from "../test/render.js";
import { WorkflowDesignerPage } from "./WorkflowDesignerPage.js";

const ENTITY = "test.Customer";
const WORKFLOW: WorkflowDefinition = {
  workflow: "Approval",
  entity: ENTITY,
  state_field: "workflow_state",
  initial_state: "Draft",
  states: [
    { name: "Draft", docstatus: 0, edit_roles: null },
    { name: "Pending", docstatus: 0, edit_roles: [], read_only: ["x_gone"] },
    { name: "Approved", docstatus: 1 },
  ],
  transitions: [
    { name: "Send", from: "Draft", to: "Pending", roles: ["Clerk"] },
    { name: "Approve", from: "Pending", to: "Approved", roles: ["Boss"] },
  ],
};

function answer(problem: string | null, base: WorkflowDefinition | null = null): WorkflowResponse {
  return {
    entity: ENTITY,
    workflow: WORKFLOW,
    base,
    customized: true,
    orphaned: problem !== null,
    orphan_reason: problem,
  };
}

function openDesigner(): void {
  renderWithProviders(
    <Routes>
      <Route path="/app/admin/workflows/:entity" element={<WorkflowDesignerPage />} />
    </Routes>,
    { route: `/app/admin/workflows/${ENTITY}` },
  );
  useSessionStore.getState().setSession({
    tenantId: "tenant-1",
    userId: "user-1",
    email: "test@example.com",
    accessToken: "test-token",
    roles: ["Tenant Admin"],
  });
}

describe("<WorkflowDesignerPage>", () => {
  it("says what is wrong, and a save keeps the states nobody may edit locked", async () => {
    let saved: { states: { name: string; edit_roles?: string[] }[] } | null = null;
    server.use(
      http.get(`/api/v1/meta/${ENTITY}/workflow`, () => HttpResponse.json(answer("locks x_gone"))),
      http.put(`/api/v1/meta/${ENTITY}/workflow`, async ({ request }) => {
        saved = (await request.json()) as typeof saved;
        return HttpResponse.json(answer(null));
      }),
    );
    openDesigner();

    expect(await screen.findByText(/locks x_gone/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save workflow" }));
    expect(await screen.findByText("Workflow saved.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const states = saved!.states;
    expect(states.find((state) => state.name === "Pending")?.edit_roles).toEqual([]);
    expect(states.find((state) => state.name === "Draft")).not.toHaveProperty("edit_roles");
  });

  it("takes over a step the module added, with its state", async () => {
    let saved: Pick<WorkflowDefinition, "states" | "transitions"> | null = null;
    const base: WorkflowDefinition = {
      ...WORKFLOW,
      states: [...WORKFLOW.states, { name: "Rejected", docstatus: 0, edit_roles: ["Clerk"] }],
      transitions: [
        ...WORKFLOW.transitions,
        { name: "Reject", from: "Pending", to: "Rejected", roles: ["Boss"], require_comment: true },
      ],
    };
    server.use(
      http.get(`/api/v1/meta/${ENTITY}/workflow`, () => HttpResponse.json(answer(null, base))),
      http.put(`/api/v1/meta/${ENTITY}/workflow`, async ({ request }) => {
        saved = (await request.json()) as typeof saved;
        return HttpResponse.json({ ...answer(null, base), workflow: base });
      }),
    );
    openDesigner();
    expect(await screen.findByRole("note")).toHaveTextContent("Your workflow works without it.");
    await userEvent.click(
      await screen.findByRole("button", { name: "Add Reject: Pending → Rejected" }),
    );
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
    const [draftLock] = screen.getAllByRole("checkbox", { name: "Nobody edits in this state" });
    const [draftRoles] = screen.getAllByLabelText("Edit roles (comma-separated)");
    expect(draftRoles).toHaveAttribute("placeholder", "e.g. Purchase User, Purchase Manager");
    await userEvent.click(draftLock!);
    expect(draftRoles).toBeDisabled();
    expect(draftRoles).not.toHaveAttribute("placeholder");
    await userEvent.click(screen.getByRole("button", { name: "Save workflow" }));
    expect(await screen.findByText("Workflow saved.")).toBeInTheDocument();
    expect(saved!.transitions.at(-1)).toMatchObject({
      name: "Reject",
      roles: ["Boss"],
      require_comment: true,
    });
    expect(saved!.states.at(-1)).toMatchObject({ name: "Rejected", edit_roles: ["Clerk"] });
    expect(saved!.states[0]).toMatchObject({ name: "Draft", edit_roles: [] });
  });

  it("does not call a blocked workflow working beside the steps it offers", async () => {
    const base: WorkflowDefinition = {
      ...WORKFLOW,
      transitions: [
        ...WORKFLOW.transitions,
        { name: "Revise", from: "Pending", to: "Draft", roles: ["Clerk"] },
      ],
    };
    server.use(
      http.get(`/api/v1/meta/${ENTITY}/workflow`, () =>
        HttpResponse.json(answer("locks x_gone", base)),
      ),
    );
    openDesigner();
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent("The module also offers a step");
    expect(note).not.toHaveTextContent("works without it");
    expect(screen.getByRole("alert")).toHaveTextContent("locks x_gone");
  });
});
