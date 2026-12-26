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

function answer(problem: string | null): WorkflowResponse {
  return {
    entity: ENTITY,
    workflow: WORKFLOW,
    base: null,
    customized: true,
    orphaned: problem !== null,
    orphan_reason: problem,
  };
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

    expect(await screen.findByText(/locks x_gone/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save workflow" }));
    expect(await screen.findByText("Workflow saved.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const states = saved!.states;
    expect(states.find((state) => state.name === "Pending")?.edit_roles).toEqual([]);
    expect(states.find((state) => state.name === "Draft")).not.toHaveProperty("edit_roles");
  });
});
