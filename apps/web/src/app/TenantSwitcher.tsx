import { ApiError, useI18n, useSessionStore, useUiStore, leaveSafely } from "@justerp/engine";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Label,
  RadioGroup,
  RadioGroupItem,
  clearLinkLabelCache,
} from "@justerp/ui";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronsUpDown } from "lucide-react";
import { useEffect, useState, type SyntheticEvent, type JSX } from "react";
import { getApi } from "./api.js";
import { refreshSessionAfterSwitch } from "./session.js";
import { useTenantMemberships } from "./useTenantMemberships.js";

export interface TenantSwitcherDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/**
 * Tenant switch dialog body (`ARCHITECTURE.md` §15.1, §17.1): the user's
 * memberships (`GET /session/tenants`, name + slug) as a radio group;
 * picking one calls `POST /session/switch-tenant`, then fetches a fresh
 * access token from the auth sidecar so the next JWT carries the new
 * `tenant_id` claim,
 * then the query cache is cleared so no row from the previous tenant
 * survives the switch. A 403 means "not a member of that tenant" and never
 * signs the still-valid session out (see `ApiClient.switchTenant`).
 * Controlled so the shell's user menu and the switcher button share it.
 */
export function TenantSwitcherDialog({
  open,
  onOpenChange,
}: TenantSwitcherDialogProps): JSX.Element {
  const pushToast = useUiStore((state) => state.pushToast);
  const queryClient = useQueryClient();
  const { t } = useI18n();
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const tenantsQuery = useQuery({
    queryKey: ["session", "tenants"],
    queryFn: () => getApi().listTenants(),
    enabled: open,
    staleTime: 30_000,
  });
  const memberships = tenantsQuery.data ?? [];

  // Preselect the first non-current membership once the list loads; reset
  // whenever the dialog closes so a stale pick never survives a reopen.
  useEffect(() => {
    if (!open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setSelected(null);
      return;
    }
    if (tenantsQuery.data === undefined || selected !== null) return;
    const first =
      tenantsQuery.data.find((member) => !member.current && member.status !== "suspended") ??
      tenantsQuery.data[0];
    setSelected(first?.id ?? null);
  }, [open, tenantsQuery.data, selected]);

  function close(): void {
    setError(null);
    onOpenChange(false);
  }

  function onSwitch(event: SyntheticEvent): void {
    event.preventDefault();
    if (selected === null || pending) return;
    // Every open form belongs to the current tenant and goes with it.
    leaveSafely(() => void switchTo(selected));
  }

  async function switchTo(tenantId: string): Promise<void> {
    setError(null);
    setPending(true);
    try {
      await getApi().switchTenant(tenantId);
      await refreshSessionAfterSwitch();
      // Tenant-scoped caches must not leak across tenants: drop everything
      // and let the mounted queries (navigation, lists, documents) refetch
      // under the new tenant.
      queryClient.clear();
      clearLinkLabelCache();
      setSelected(null);
      onOpenChange(false);
      pushToast({ title: t("shell.nav.tenant_switched"), variant: "success" });
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : caught instanceof Error
            ? caught.message
            : t("shell.nav.tenant_switch_failed"),
      );
    } finally {
      setPending(false);
    }
  }

  const selectedMembership = memberships.find((member) => member.id === selected);
  const switchDisabled =
    pending ||
    selected === null ||
    selectedMembership?.current === true ||
    selectedMembership?.status === "suspended";

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) setError(null);
        onOpenChange(next);
      }}
    >
      <DialogContent aria-label={t("shell.nav.switch_tenant")}>
        <DialogHeader>
          <DialogTitle>{t("shell.nav.tenant_title")}</DialogTitle>
          <DialogDescription>{t("shell.nav.tenant_description")}</DialogDescription>
        </DialogHeader>
        {tenantsQuery.isPending && <p role="status">{t("shell.nav.tenant_loading")}</p>}
        {tenantsQuery.isError && (
          <div>
            <p role="alert" className="text-sm text-destructive">
              {t("shell.nav.tenant_load_failed")}
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="mt-2"
              onClick={() => void tenantsQuery.refetch()}
            >
              {t("shell.nav.retry")}
            </Button>
          </div>
        )}
        {tenantsQuery.data !== undefined && (
          <form aria-label={t("shell.nav.switch_tenant")} onSubmit={onSwitch}>
            <fieldset>
              <legend className="text-sm font-medium">{t("shell.nav.tenant_yours")}</legend>
              {memberships.length === 1 && (
                <p className="mt-1 text-sm text-muted-foreground">{t("shell.nav.tenant_only")}</p>
              )}
              <RadioGroup
                value={selected ?? ""}
                onValueChange={setSelected}
                className="mt-2 flex flex-col gap-1"
                aria-label={t("shell.nav.tenant_yours")}
              >
                {memberships.map((member) => (
                  <div key={member.id}>
                    <Label
                      htmlFor={`tenant-${member.id}`}
                      className="flex cursor-pointer items-center gap-2 rounded-md border border-input px-3 py-2 text-sm font-normal"
                    >
                      <RadioGroupItem
                        id={`tenant-${member.id}`}
                        value={member.id}
                        disabled={pending || member.current || member.status === "suspended"}
                      />
                      <span>
                        {member.name}{" "}
                        <span className="text-xs text-muted-foreground">({member.slug})</span>
                        {member.current && (
                          <span className="ml-1 text-xs text-muted-foreground">
                            {t("shell.nav.tenant_current")}
                          </span>
                        )}
                        {member.status === "suspended" && (
                          <span className="ml-1 text-xs text-muted-foreground">
                            {t("shell.nav.tenant_suspended")}
                          </span>
                        )}
                      </span>
                    </Label>
                  </div>
                ))}
              </RadioGroup>
            </fieldset>
            {error !== null && (
              <p role="alert" className="mt-2 text-sm text-destructive">
                {error}
              </p>
            )}
            <DialogFooter className="mt-3">
              <Button type="button" variant="outline" disabled={pending} onClick={close}>
                {t("shell.nav.tenant_cancel")}
              </Button>
              <Button type="submit" disabled={switchDisabled}>
                {pending ? t("shell.nav.tenant_switching") : t("shell.nav.tenant_switch")}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function ShortTenant({ id }: { id: string | null }): JSX.Element {
  const { t } = useI18n();
  if (id === null || id === "") return <>{t("shell.nav.tenant_none")}</>;
  return <>{id.length > 13 ? `${id.slice(0, 8)}…` : id}</>;
}

function initials(name: string | null): string {
  if (name === null || name === "") return "–";
  const words = name.split(/[^A-Za-z0-9]+/).filter((word) => word !== "");
  if (words.length === 0) return name.slice(0, 2).toUpperCase();
  const first = words[0]?.[0] ?? "";
  const second = words.length > 1 ? (words[1]?.[0] ?? "") : (words[0]?.[1] ?? "");
  return `${first}${second}`.toUpperCase();
}

/**
 * Tenant switcher button + dialog. The button shows the active tenant as a
 * 32px square avatar with the tenant's initials on `primary`, the
 * tenant name and slug, and an up-down icon; it opens the switch dialog.
 * The raw tenant id stays in the accessible label so automation and tests
 * can assert the switch result.
 */
export function TenantSwitcher({
  onOpen,
  logoUrl,
}: {
  onOpen?: () => void;
  /** Tenant or company logo (issue 109): replaces the initials avatar. */
  logoUrl?: string | null;
}): JSX.Element {
  const tenantId = useSessionStore((state) => state.tenantId);
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const tenantsQuery = useTenantMemberships();
  const current =
    tenantsQuery.data?.find((member) => member.id === tenantId) ??
    tenantsQuery.data?.find((member) => member.current);

  return (
    <div className="flex items-center gap-2">
      <span
        aria-label={t("shell.nav.tenant_active")}
        title={tenantId ?? undefined}
        className="sr-only"
      >
        <ShortTenant id={tenantId} />
      </span>
      <button
        type="button"
        aria-haspopup="dialog"
        // With the words on the button: speech input goes by them.
        aria-label={[t("shell.nav.switch_tenant"), current?.name, current?.slug]
          .filter((part) => part !== undefined)
          .join(" ")}
        onClick={() => {
          setOpen(true);
          onOpen?.();
        }}
        className="flex min-h-[44px] items-center gap-2 rounded-md px-2 py-1 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
      >
        {logoUrl != null && logoUrl !== "" ? (
          <img
            src={logoUrl}
            alt=""
            aria-hidden="true"
            className="size-8 shrink-0 rounded-md object-contain"
          />
        ) : (
          <span
            aria-hidden="true"
            className="flex size-8 shrink-0 items-center justify-center rounded-md bg-primary text-xs font-semibold text-primary-foreground"
          >
            {initials(current?.name ?? tenantId)}
          </span>
        )}
        <span className="min-w-0">
          <span className="block truncate text-sm font-medium text-sidebar-foreground">
            {current?.name ?? <ShortTenant id={tenantId} />}
          </span>
          {/* NB: `/70` modifiers do not apply to var-based token colors in
              Tailwind 3 (nothing is generated); `opacity-70` dims instead. */}
          <span className="block truncate text-xs text-sidebar-foreground opacity-70">
            {current?.slug ?? <ShortTenant id={tenantId} />}
          </span>
        </span>
        <ChevronsUpDown
          className="size-4 shrink-0 text-sidebar-foreground opacity-70"
          aria-hidden="true"
        />
      </button>
      <TenantSwitcherDialog open={open} onOpenChange={setOpen} />
    </div>
  );
}
