import { describe, expect, it } from "vitest";
import type { WorkflowDefinition } from "./types.js";
import {
  availableTransitions,
  canEditInState,
  lockedFieldsForState,
  satisfiesCondition,
  stateStyleTone,
  workflowStateDef,
} from "./workflows.js";

const WORKFLOW: WorkflowDefinition = {
  workflow: "PO Approval",
  entity: "test.PO",
  state_field: "workflow_state",
  initial_state: "Draft",
  states: [
    { name: "Draft", docstatus: 0, edit_roles: ["Purchase User"] },
    { name: "Pending Approval", docstatus: 0, edit_roles: [], read_only: ["total"] },
    { name: "Approved", docstatus: 1, style: "success" },
  ],
  transitions: [
    {
      name: "Submit for Approval",
      from: "Draft",
      to: "Pending Approval",
      roles: ["Purchase User"],
    },
    {
      name: "Approve",
      from: "Pending Approval",
      to: "Approved",
      roles: ["Purchase Manager"],
      condition: "doc.total <= 100",
    },
    {
      name: "Reject",
      from: "Pending Approval",
      to: "Draft",
      roles: ["Purchase Manager"],
      require_comment: true,
    },
  ],
};

describe("workflow helpers", () => {
  it("finds state definitions", () => {
    expect(workflowStateDef(WORKFLOW, "Draft")?.docstatus).toBe(0);
    expect(workflowStateDef(WORKFLOW, "Missing")).toBeUndefined();
    expect(workflowStateDef(null, "Draft")).toBeUndefined();
  });

  it("filters transitions by state, roles and conditions", () => {
    expect(
      availableTransitions(WORKFLOW, "Draft", { total: 50 }, ["Purchase User"]).map(
        (item) => item.name,
      ),
    ).toEqual(["Submit for Approval"]);
    expect(availableTransitions(WORKFLOW, "Draft", { total: 50 }, ["Visitor"])).toEqual([]);
    expect(
      availableTransitions(WORKFLOW, "Pending Approval", { total: 50 }, ["Purchase Manager"]).map(
        (item) => item.name,
      ),
    ).toEqual(["Approve", "Reject"]);
    expect(
      availableTransitions(WORKFLOW, "Pending Approval", { total: 500 }, ["Purchase Manager"]).map(
        (item) => item.name,
      ),
    ).toEqual(["Reject"]);
  });

  it("defaults a missing state to the initial state", () => {
    expect(
      availableTransitions(WORKFLOW, null, { total: 1 }, ["Purchase User"]).map(
        (item) => item.name,
      ),
    ).toEqual(["Submit for Approval"]);
  });

  it("returns no transitions without a workflow", () => {
    expect(availableTransitions(null, "Draft", {}, ["Purchase User"])).toEqual([]);
  });

  it("checks edit rights per state", () => {
    expect(canEditInState(WORKFLOW, "Draft", ["Purchase User"])).toBe(true);
    expect(canEditInState(WORKFLOW, "Draft", ["Visitor"])).toBe(false);
    // Empty edit_roles locks the state to transitions only.
    expect(canEditInState(WORKFLOW, "Pending Approval", ["Purchase Manager"])).toBe(false);
    // Omitted edit_roles means no workflow restriction.
    expect(canEditInState(WORKFLOW, "Approved", ["Visitor"])).toBe(true);
  });

  it("reports locked fields with the state", () => {
    expect(lockedFieldsForState(WORKFLOW, "Pending Approval")).toEqual(["total"]);
    expect(lockedFieldsForState(WORKFLOW, "Draft")).toEqual([]);
  });

  it("evaluates conditions and hides unparsable ones", () => {
    expect(satisfiesCondition(null, {}, [])).toBe(true);
    expect(satisfiesCondition("doc.total > 10", { total: 20 }, [])).toBe(true);
    expect(satisfiesCondition("doc.total > 10", { total: 5 }, [])).toBe(false);
    expect(satisfiesCondition("doc.total >>", { total: 5 }, [])).toBe(false);
  });

  it("maps state styles to badge tones", () => {
    expect(stateStyleTone("success")).toBe("success");
    expect(stateStyleTone("bogus")).toBe("neutral");
    expect(stateStyleTone(null)).toBe("neutral");
  });
});
