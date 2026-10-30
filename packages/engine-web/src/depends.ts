import { evaluateExpression, isTruthy, type ExpressionContext } from "./expressions/index.js";

/**
 * Decide whether a field is visible from its `depends_on` expression
 * (ARCHITECTURE.md §17.2). The expression runs in the shared safe evaluator
 * against `{ doc, user, today }`, so the frontend and backend agree.
 *
 * - missing or blank `depends_on` means always visible;
 * - otherwise visible exactly when the expression is truthy;
 * - an invalid expression fails open (visible), so a typo can never hide
 *   data entry without a trace. Callers that need to surface the typo can
 *   run `parseExpression` themselves and report the error.
 */
export function shouldShowField(
  dependsOn: string | null | undefined,
  doc?: unknown,
  context?: Omit<ExpressionContext, "doc">,
): boolean {
  if (dependsOn === null || dependsOn === undefined) return true;
  if (dependsOn.trim().length === 0) return true;
  try {
    return isTruthy(evaluateExpression(dependsOn, { ...context, doc }));
  } catch {
    return true;
  }
}
