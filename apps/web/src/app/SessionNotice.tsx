import { useI18n } from "@justerp/engine";
import { Button, buttonVariants } from "@justerp/ui";
import type { JSX } from "react";
import { useSessionProblem } from "./session.js";

/**
 * Shown while input keeps a page open whose session can not save it:
 * what happened, and how to get back to saving without losing the input.
 */
export function SessionNotice(): JSX.Element | null {
  const { t } = useI18n();
  const problem = useSessionProblem();
  if (problem === null) return null;
  const ended = problem === "ended";
  return (
    <div
      role="alert"
      className="sticky top-[calc(3.5rem+env(safe-area-inset-top)+1px)] z-20 flex flex-wrap items-center justify-between gap-2 border-b border-border bg-warning-soft px-4 py-3 text-sm text-warning-soft-foreground md:top-0"
    >
      <p className="min-w-0 flex-1 basis-60">
        <strong className="block font-semibold">
          {ended ? t("auth.session.ended_title") : t("auth.session.tenant_title")}
        </strong>
        {ended ? t("auth.session.ended_body") : t("auth.session.tenant_body")}
      </p>
      {!ended && (
        // Loading the page again starts it in the session's own tenant.
        <Button variant="outline" size="sm" onClick={() => window.location.reload()}>
          {t("auth.session.tenant_continue")}
        </Button>
      )}
      {ended && (
        <a
          href="/login"
          target="_blank"
          rel="noreferrer"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          {t("auth.session.sign_in")}
        </a>
      )}
    </div>
  );
}
