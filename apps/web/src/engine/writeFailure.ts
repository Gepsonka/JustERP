import {
  ApiError,
  isAnswerMissing,
  isRetryableConflict,
  type I18nContextValue,
} from "@justerp/engine";

/** Whether the tenant is suspended. The app says so itself, wherever somebody is. */
export function isSuspension(caught: unknown): boolean {
  return caught instanceof ApiError && caught.isTenantSuspended();
}

/** What to say about a write that is worth another try as it is, or null. */
export function failureToRepeat(caught: unknown, t: I18nContextValue["t"]): string | null {
  if (isRetryableConflict(caught)) return t("write.collided");
  return isAnswerMissing(caught) ? t("write.unanswered") : null;
}
