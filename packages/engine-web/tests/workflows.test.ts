import { describe, expect, it } from "vitest";
import type { WorkflowDefinition } from "../src/types.js";
import {
  availableTransitions,
  cancelsByTransition,
  canEditInState,
  lockedFieldsForState,
  placeInWorkflow,
  satisfiesCondition,
  stateStyleTone,
  workflowStateDef,
} from "../src/workflows.js";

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
    const open = (workflow_state: string, total: number, role: string) =>
      availableTransitions(WORKFLOW, { workflow_state, total }, [role]).map((item) => item.name);
    expect(open("Draft", 50, "Purchase User")).toEqual(["Submit for Approval"]);
    expect(open("Draft", 50, "Visitor")).toEqual([]);
    expect(open("Pending Approval", 50, "Purchase Manager")).toEqual(["Approve", "Reject"]);
    expect(open("Pending Approval", 500, "Purchase Manager")).toEqual(["Reject"]);
  });

  it("places a document by its state and docstatus", () => {
    expect(placeInWorkflow(WORKFLOW, 0, "Pending Approval")).toBe("Pending Approval");
    expect(placeInWorkflow(WORKFLOW, 1, "Approved")).toBe("Approved");
    // A draft in an unknown or submitted state starts over.
    expect(placeInWorkflow(WORKFLOW, 0, null)).toBe("Draft");
    expect(placeInWorkflow(WORKFLOW, 0, "Gone")).toBe("Draft");
    expect(placeInWorkflow(WORKFLOW, 0, "Approved")).toBe("Draft");
    expect(placeInWorkflow(WORKFLOW, 1, "Draft")).toBeNull();
    expect(placeInWorkflow(WORKFLOW, 2, null)).toBeNull();
  });

  it("offers only the cancel to a submitted document without a place", () => {
    const cancelling: WorkflowDefinition = {
      ...WORKFLOW,
      states: [...WORKFLOW.states, { name: "Cancelled", docstatus: 2 }],
      transitions: [
        ...WORKFLOW.transitions,
        { name: "Cancel", from: "Approved", to: "Cancelled", roles: ["Purchase Manager"] },
      ],
    };
    const stray = { docstatus: 1, workflow_state: "Draft" };
    const roles = ["Purchase User", "Purchase Manager"];
    expect(availableTransitions(cancelling, stray, roles).map((item) => item.name)).toEqual([
      "Cancel",
    ]);
    expect(availableTransitions(WORKFLOW, stray, roles)).toEqual([]);
    // A cancelled one has nowhere to go.
    const cancelled = { docstatus: 2, workflow_state: "Approved" };
    expect(availableTransitions(cancelling, cancelled, roles)).toEqual([]);
    expect(cancelsByTransition(cancelling)).toBe(true);
    expect(cancelsByTransition(WORKFLOW)).toBe(false);
  });

  it("defaults a missing state to the initial state", () => {
    expect(
      availableTransitions(WORKFLOW, { total: 1 }, ["Purchase User"]).map((item) => item.name),
    ).toEqual(["Submit for Approval"]);
  });

  it("returns no transitions without a workflow", () => {
    expect(availableTransitions(null, {}, ["Purchase User"])).toEqual([]);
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
