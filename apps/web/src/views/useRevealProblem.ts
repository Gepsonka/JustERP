import { useEffect, useRef, type RefObject } from "react";

const PROBLEM = '[data-form-problem], [aria-invalid="true"], [data-invalid]';
const FOCUSABLE = "button, input, select, textarea, a[href], [tabindex]";

/** Messages inside a form error tree (fields, and cells of child rows). */
export function errorMessages(errors: unknown): string[] {
  if (typeof errors !== "object" || errors === null) return [];
  const { message } = errors as { message?: unknown };
  if (typeof message === "string" && message !== "") return [message];
  return Object.entries(errors).flatMap(([key, child]) =>
    key === "ref" ? [] : errorMessages(child),
  );
}

export interface RevealProblemOptions {
  root: RefObject<HTMLElement | null>;
  /** Counts failed saves and actions. */
  failures: number;
  /** Fields are disabled, and so can not take the focus, while this is true. */
  busy: boolean;
  /** Nothing on the page shows the problem (the field is hidden, say). */
  onNothingShown: () => void;
}

/**
 * After a failed save or action, bring the first problem on the page into
 * view and move the focus there. The actions are pinned to the screen, so
 * without this a failure can happen a page length away from the button.
 */
export function useRevealProblem({
  root,
  failures,
  busy,
  onNothingShown,
}: RevealProblemOptions): void {
  const shown = useRef(failures);
  const nothingShown = useRef(onNothingShown);
  useEffect(() => {
    nothingShown.current = onNothingShown;
  });
  useEffect(() => {
    if (busy || shown.current === failures) return;
    shown.current = failures;
    const problem = [...(root.current?.querySelectorAll<HTMLElement>(PROBLEM) ?? [])].find(
      // A tab that is not open may still be on the page.
      (element) => element.closest("[hidden]") === null,
    );
    if (problem === undefined) {
      nothingShown.current();
      return;
    }
    const target = problem.matches(FOCUSABLE)
      ? problem
      : (problem.querySelector<HTMLElement>(FOCUSABLE) ?? problem);
    target.focus({ preventScroll: true });
    problem.scrollIntoView({ block: "center" });
  }, [root, failures, busy]);
}
