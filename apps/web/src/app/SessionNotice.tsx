import { useI18n, useSessionStore } from "@justerp/engine";
import { Button, buttonVariants } from "@justerp/ui";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type JSX } from "react";
import { getApi } from "./api.js";
import { refreshAccessToken, useSessionProblem, type SessionProblem } from "./session.js";
import { sessionTenantsKey } from "./useTenantMemberships.js";

const TITLES = {
  ended: "auth.session.ended_title",
  tenant: "auth.session.tenant_title",
  unavailable: "auth.session.unavailable_title",
  suspended: "auth.session.suspended_title",
  no_tenant: "auth.session.no_tenant_title",
} as const satisfies Record<SessionProblem, string>;
const BODIES = {
  ended: "auth.session.ended_body",
  tenant: "auth.session.tenant_body",
  unavailable: "auth.session.unavailable_body",
  suspended: "auth.session.suspended_unsaved",
  no_tenant: "auth.session.no_tenant_unsaved",
} as const satisfies Record<SessionProblem, string>;

/** A quick refusal would otherwise look as if the button did nothing. */
const SHORTEST_TRY_MS = 600;

/**
 * Asks at once; the session itself asks again after ever longer pauses. The
 * button keeps the focus while it works, and its new text is read out: it is
 * inside an alert.
 */
export function TryAgain(): JSX.Element {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [trying, setTrying] = useState(false);

  async function tryAgain(): Promise<void> {
    if (trying) return;
    setTrying(true);
    await Promise.all([
      refreshAccessToken().catch(() => undefined),
      new Promise((resolve) => setTimeout(resolve, SHORTEST_TRY_MS)),
    ]);
    // Another tenant may have been reopened, or let this person in, meanwhile.
    void queryClient.invalidateQueries({ queryKey: sessionTenantsKey });
    setTrying(false);
  }

  return (
    <Button
      variant="outline"
      size="sm"
      aria-disabled={trying}
      className="aria-disabled:opacity-50"
      onClick={() => void tryAgain()}
    >
      {trying ? t("auth.session.unavailable_retrying") : t("auth.session.unavailable_retry")}
    </Button>
  );
}

/** Instead of the sign-in page while nobody can say whether there is a session. */
export function SessionUnavailable(): JSX.Element {
  const { t } = useI18n();
  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <div role="alert" className="flex max-w-sm flex-col items-start gap-3">
        <h1 className="text-xl font-semibold text-foreground">
          {t("auth.session.unavailable_title")}
        </h1>
        <p className="text-sm text-muted-foreground">{t("auth.session.unavailable_start")}</p>
        <TryAgain />
      </div>
    </main>
  );
}

/** What can still be done with a page of the tenant before, once that is known. */
function OldPageAdvice(): JSX.Element | null {
  const { t } = useI18n();
  const tenantId = useSessionStore((state) => state.tenantId);
  // Asked anew: the list in the cache may be from before somebody was put out.
  const { data } = useQuery({
    queryKey: [...sessionTenantsKey, "of-old-page"],
    queryFn: () => getApi().listTenants(),
    gcTime: 0,
    staleTime: 0,
  });
  if (data === undefined) return null;
  const maySwitchBack = data.some((tenant) => tenant.id === tenantId);
  return <> {t(maySwitchBack ? "auth.session.tenant_back" : "auth.session.tenant_left")}</>;
}

/**
 * Shown while the page can not save, or may not be able to soon: what
 * happened, and how to get back to saving without losing the input.
 */
export function SessionNotice(): JSX.Element | null {
  const { t } = useI18n();
  const problem = useSessionProblem();
  if (problem === null) return null;
  return (
    <div
      role="alert"
      className="sticky top-[calc(3.5rem+env(safe-area-inset-top)+1px)] z-20 flex flex-wrap items-center justify-between gap-2 border-b border-border bg-warning-soft px-4 py-3 text-sm text-warning-soft-foreground md:top-0"
    >
      <p className="min-w-0 flex-1 basis-60">
        <strong className="block font-semibold">{t(TITLES[problem])}</strong>
        {t(BODIES[problem])}
        {problem === "tenant" && <OldPageAdvice />}
      </p>
      {(problem === "unavailable" || problem === "suspended" || problem === "no_tenant") && (
        <TryAgain />
      )}
      {problem === "tenant" && (
        // Loading the page again starts it in the session's own tenant.
        <Button variant="outline" size="sm" onClick={() => window.location.reload()}>
          {t("auth.session.tenant_continue")}
        </Button>
      )}
      {problem === "ended" && (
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
