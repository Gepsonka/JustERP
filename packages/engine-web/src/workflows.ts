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
import type { Document, WorkflowDefinition, WorkflowState, WorkflowTransition } from "./types.js";

/** Find one state by name (undefined for unknown or missing workflows). */
export function workflowStateDef(
  workflow: WorkflowDefinition | null | undefined,
  stateName: string | null | undefined,
): WorkflowState | undefined {
  if (workflow == null || stateName == null) return undefined;
  return workflow.states.find((state) => state.name === stateName);
}

/** Whether `roles` may edit a document sitting in `stateName`. */
export function canEditInState(
  workflow: WorkflowDefinition | null | undefined,
  stateName: string | null | undefined,
  roles: readonly string[],
): boolean {
  const state = workflowStateDef(workflow, stateName ?? workflow?.initial_state);
  if (state === undefined) return true;
  const editRoles = state.edit_roles;
  if (editRoles == null) return true;
  if (editRoles.length === 0) return false;
  return roles.some((role) => editRoles.includes(role));
}

/** Fields the state locks read-only (empty outside a workflow). */
export function lockedFieldsForState(
  workflow: WorkflowDefinition | null | undefined,
  stateName: string | null | undefined,
): string[] {
  const state = workflowStateDef(workflow, stateName ?? workflow?.initial_state);
  return state?.read_only ?? [];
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
        today: new Date().toISOString().slice(0, 10),
      }),
    );
  } catch {
    return false;
  }
}

/** Transitions the caller may take from `currentState` right now. */
export function availableTransitions(
  workflow: WorkflowDefinition | null | undefined,
  currentState: string | null | undefined,
  doc: Document,
  roles: readonly string[],
): WorkflowTransition[] {
  if (workflow == null) return [];
  const from = currentState ?? workflow.initial_state;
  return workflow.transitions.filter((transition) => {
    if (transition.from !== from) return false;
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
