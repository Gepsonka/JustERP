/**
 * Workflow helpers for forms and lists (issue #44, `ARCHITECTURE.md` §16).
 *
 * Mirrors `erp_core.metadata.workflows.find_available_transitions` on the
 * client so the form can show exactly the transitions the caller may take
 * now: same-state filter, role intersection, then the safe-expression
 * condition over `{ doc, user, today }`. The server re-checks everything;
 * a condition that fails to parse hides the transition instead of
 * breaking the form.
 */
import { evaluateExpression, isTruthy } from "./expressions/index.js";
import { today } from "./moments.js";
import type {
  Document,
  FieldDef,
  WorkflowDefinition,
  WorkflowState,
  WorkflowTransition,
} from "./types.js";

/** Find one state by name (undefined for unknown or missing workflows). */
export function workflowStateDef(
  workflow: WorkflowDefinition | null | undefined,
  stateName: string | null | undefined,
): WorkflowState | undefined {
  if (workflow == null || stateName == null) return undefined;
  return workflow.states.find((state) => state.name === stateName);
}

/**
 * The state as a select field, which the metadata does not list, so that
 * lists, boards and the history show it like any other choice.
 */
export function workflowStateField(workflow: WorkflowDefinition, label: string): FieldDef {
  return {
    name: workflow.state_field,
    type: "select",
    label,
    read_only: true,
    options: {
      choices: workflow.states.map((state) => ({
        value: state.name,
        label: state.label ?? state.name,
      })),
    },
  };
}

/**
 * The state a document is in, or `null` when it has none. The stored state
 * counts only while the workflow has it with the document's own `docstatus`;
 * a draft is otherwise in the initial state (mirrors the kernel's
 * `place_in_workflow`).
 */
export function placeInWorkflow(
  workflow: WorkflowDefinition,
  docstatus: number,
  stored: string | null | undefined,
): string | null {
  if (workflowStateDef(workflow, stored)?.docstatus === docstatus) return stored ?? null;
  return docstatus === 0 ? workflow.initial_state : null;
}

/** Whether the workflow itself cancels, which takes the plain Cancel away. */
export function cancelsByTransition(workflow: WorkflowDefinition): boolean {
  return workflow.states.some((state) => state.docstatus === 2);
}

/** Whether `roles` may edit a document sitting in `stateName`. */
export function canEditInState(
  workflow: WorkflowDefinition | null | undefined,
  stateName: string | null | undefined,
  roles: readonly string[],
): boolean {
  const state = workflowStateDef(workflow, stateName);
  if (state === undefined) return true;
  const editRoles = state.edit_roles;
  if (editRoles == null) return true;
  if (editRoles.length === 0) return false;
  return roles.some((role) => editRoles.includes(role));
}

/** The roles a state leaves editing to; empty when nobody edits there or anyone may. */
export function editRolesOfState(
  workflow: WorkflowDefinition | null | undefined,
  stateName: string | null | undefined,
): readonly string[] {
  return workflowStateDef(workflow, stateName)?.edit_roles ?? [];
}

/** Fields the state locks read-only (empty outside a workflow). */
export function lockedFieldsForState(
  workflow: WorkflowDefinition | null | undefined,
  stateName: string | null | undefined,
): string[] {
  return workflowStateDef(workflow, stateName)?.read_only ?? [];
}

/** Evaluate a transition condition; unparsable hides the transition. */
export function satisfiesCondition(
  condition: string | null | undefined,
  doc: Document,
  roles: readonly string[],
): boolean {
  if (condition == null || condition.trim() === "") return true;
  try {
    return isTruthy(
      evaluateExpression(condition, {
        doc,
        user: { roles: [...roles] },
        today: today(),
      }),
    );
  } catch {
    return false;
  }
}

/**
 * Transitions the caller may take on `doc` right now. A submitted document
 * without a place in the workflow can only be cancelled.
 */
export function availableTransitions(
  workflow: WorkflowDefinition | null | undefined,
  doc: Document,
  roles: readonly string[],
): WorkflowTransition[] {
  if (workflow == null) return [];
  const docstatus = typeof doc.docstatus === "number" ? doc.docstatus : 0;
  const stored = typeof doc.workflow_state === "string" ? doc.workflow_state : null;
  const place = placeInWorkflow(workflow, docstatus, stored);
  return workflow.transitions.filter((transition) => {
    const open =
      place !== null
        ? transition.from === place
        : docstatus === 1 && workflowStateDef(workflow, transition.to)?.docstatus === 2;
    if (!open) return false;
    if (!transition.roles.some((role) => roles.includes(role))) return false;
    return satisfiesCondition(transition.condition, doc, roles);
  });
}

/** Badge tone for a workflow state style (falls back to `neutral`). */
export function stateStyleTone(
  style: string | null | undefined,
): "neutral" | "info" | "success" | "warning" | "danger" {
  switch (style) {
    case "info":
      return "info";
    case "success":
      return "success";
    case "warning":
      return "warning";
    case "danger":
      return "danger";
    default:
      return "neutral";
  }
}
