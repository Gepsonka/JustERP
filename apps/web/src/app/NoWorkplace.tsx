/** What somebody sees who is signed in and can't work: nothing here ends the session. */
import { useI18n } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { useState, type JSX, type ReactNode } from "react";
import { useAuth } from "./auth.js";
import { TryAgain } from "./SessionNotice.js";
import { TenantSwitcherDialog } from "./TenantSwitcher.js";
import { useTenantMemberships } from "./useTenantMemberships.js";

function Page({ title, children }: { title: string; children: ReactNode }): JSX.Element {
  const { t } = useI18n();
  const { signOut } = useAuth();
  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <div className="flex max-w-md flex-col items-start gap-3">
        <h1 className="text-xl font-semibold text-foreground">{title}</h1>
        {children}
        <div className="flex flex-wrap gap-2">
          <TryAgain />
          <Button variant="ghost" size="sm" onClick={() => void signOut()}>
            {t("shell.nav.sign_out")}
          </Button>
        </div>
      </div>
    </main>
  );
}

/** The operator has suspended the tenant (`erp tenant suspend`). */
export function TenantSuspended(): JSX.Element {
  const { t } = useI18n();
  const [switching, setSwitching] = useState(false);
  const tenants = useTenantMemberships().data ?? [];
  const current = tenants.find((tenant) => tenant.current);
  const elsewhere = tenants.some((tenant) => !tenant.current && tenant.status !== "suspended");
  return (
    <Page title={t("auth.session.suspended_title")}>
      {current !== undefined && <p className="text-sm font-medium">{current.name}</p>}
      <p className="text-sm text-muted-foreground">{t("auth.session.suspended_body")}</p>
      {elsewhere && (
        <Button size="sm" onClick={() => setSwitching(true)}>
          {t("shell.nav.switch_tenant")}
        </Button>
      )}
      <TenantSwitcherDialog open={switching} onOpenChange={setSwitching} />
    </Page>
  );
}

/** No tenant lets this person in: not yet, or not any more. */
export function NoTenant(): JSX.Element {
  const { t } = useI18n();
  return (
    <Page title={t("auth.session.no_tenant_title")}>
      <p className="text-sm text-muted-foreground">{t("auth.session.no_tenant_body")}</p>
    </Page>
  );
}
