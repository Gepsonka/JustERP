/** What somebody sees who is signed in and can't work: nothing here ends the session. */
import { useI18n } from "@justerp/engine";
import { Button, Dialog, DialogContent, DialogTitle } from "@justerp/ui";
import { useEffect, useRef, useState, type JSX, type ReactNode } from "react";
import { useAuth } from "./auth.js";
import { TryAgain } from "./SessionNotice.js";
import { TenantSwitcherDialog } from "./TenantSwitcher.js";
import { useTenantMemberships } from "./useTenantMemberships.js";

const TITLE_CLASS = "text-xl font-semibold text-foreground focus:outline-none";

/** Instead of a page. The focus goes to its heading, so that a screen reader says what happened. */
function Page({ title, children }: { title: string; children: ReactNode }): JSX.Element {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <div className="flex max-w-md flex-col items-start gap-3">
        <h1 ref={heading} tabIndex={-1} className={TITLE_CLASS}>
          {title}
        </h1>
        {children}
      </div>
    </main>
  );
}

function WaysOut(): JSX.Element {
  const { t } = useI18n();
  const { signOut } = useAuth();
  return (
    <div className="flex flex-wrap gap-2">
      <TryAgain />
      <Button variant="ghost" size="sm" onClick={() => void signOut()}>
        {t("shell.nav.sign_out")}
      </Button>
    </div>
  );
}

function SuspensionDetails(): JSX.Element {
  const { t } = useI18n();
  const [switching, setSwitching] = useState(false);
  const tenants = useTenantMemberships().data ?? [];
  const current = tenants.find((tenant) => tenant.current);
  const elsewhere = tenants.some((tenant) => !tenant.current && tenant.status !== "suspended");
  return (
    <>
      {current !== undefined && <p className="text-sm font-medium">{current.name}</p>}
      <p className="text-sm text-muted-foreground">{t("auth.session.suspended_body")}</p>
      {elsewhere && (
        <Button size="sm" onClick={() => setSwitching(true)}>
          {t("shell.nav.switch_tenant")}
        </Button>
      )}
      <WaysOut />
      <TenantSwitcherDialog open={switching} onOpenChange={setSwitching} />
    </>
  );
}

/** The operator has suspended the tenant (`erp tenant suspend`). */
export function TenantSuspended(): JSX.Element {
  const { t } = useI18n();
  return (
    <Page title={t("auth.session.suspended_title")}>
      <SuspensionDetails />
    </Page>
  );
}

/**
 * The same over a page that is open. As the topmost dialog it covers and
 * silences the dialogs of that page as well, and gives the focus back to where
 * it was once the tenant is reopened.
 */
export function SuspensionCover(): JSX.Element {
  const { t } = useI18n();
  const heading = useRef<HTMLHeadingElement>(null);
  const [before] = useState(() => document.activeElement);
  return (
    <Dialog open>
      <DialogContent
        closeButton={false}
        aria-describedby={undefined}
        className="inset-0 flex h-dvh max-h-none w-full max-w-none translate-x-0 translate-y-0 items-center justify-center rounded-none border-0 px-4 shadow-none duration-0 max-md:max-h-none max-md:w-full"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          heading.current?.focus();
        }}
        onCloseAutoFocus={() => {
          if (before instanceof HTMLElement) before.focus();
        }}
        // The shortcuts of the page below, such as the command palette.
        onKeyDown={(event) => event.stopPropagation()}
      >
        <div className="flex max-w-md flex-col items-start gap-3">
          <DialogTitle asChild>
            <h1 ref={heading} tabIndex={-1} className={TITLE_CLASS}>
              {t("auth.session.suspended_title")}
            </h1>
          </DialogTitle>
          <SuspensionDetails />
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** No tenant lets this person in: not yet, or not any more. */
export function NoTenant(): JSX.Element {
  const { t } = useI18n();
  return (
    <Page title={t("auth.session.no_tenant_title")}>
      <p className="text-sm text-muted-foreground">{t("auth.session.no_tenant_body")}</p>
      <WaysOut />
    </Page>
  );
}
