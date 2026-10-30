import { useEffect, useState } from "react";
import type { FormEvent, JSX } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, useSessionStore, useUiStore } from "@justerp/engine";
import { getApi } from "./api.js";
import { refreshSessionAfterSwitch } from "./auth.js";

/**
 * Tenant switcher (`ARCHITECTURE.md` §15.1, §17.1). Shows the active tenant
 * and opens a dialog listing the user's memberships (`GET
 * /session/tenants`, tenant name + slug): picking one calls `POST
 * /session/switch-tenant`, then a Supabase `refreshSession()` so the next
 * JWT carries the new `tenant_id` claim, then the query cache is cleared so
 * no row from the previous tenant survives the switch. A 403 means "not a
 * member of that tenant" and never signs the still-valid session out (see
 * `ApiClient.switchTenant`).
 */
export function TenantSwitcher(): JSX.Element {
  const tenantId = useSessionStore((state) => state.tenantId);
  const pushToast = useUiStore((state) => state.pushToast);
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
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
      setSelected(null);
      return;
    }
    if (tenantsQuery.data === undefined || selected !== null) return;
    const first = tenantsQuery.data.find((member) => !member.current) ?? tenantsQuery.data[0];
    setSelected(first?.id ?? null);
  }, [open, tenantsQuery.data, selected]);

  // Escape closes the dialog from anywhere (focus may still sit on the
  // outside "Switch tenant" button), matching the header menu behavior.
  useEffect(() => {
    if (!open) return;
    function onKey(event: KeyboardEvent): void {
      if (event.key === "Escape") setOpen(false);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  function shortTenant(id: string | null): string {
    if (id === null || id === "") return "No tenant";
    return id.length > 13 ? `${id.slice(0, 8)}…` : id;
  }

  async function onSwitch(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (selected === null || pending) return;
    setError(null);
    setPending(true);
    try {
      await getApi().switchTenant(selected);
      await refreshSessionAfterSwitch();
      // Tenant-scoped caches must not leak across tenants: drop everything
      // and let the mounted queries (navigation, lists, documents) refetch
      // under the new tenant.
      queryClient.clear();
      setSelected(null);
      setOpen(false);
      pushToast({ title: "Tenant switched", variant: "success" });
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : caught instanceof Error
            ? caught.message
            : "Could not switch tenant.",
      );
    } finally {
      setPending(false);
    }
  }

  const selectedMembership = memberships.find((member) => member.id === selected);
  const switchDisabled = pending || selected === null || selectedMembership?.current === true;

  return (
    <div className="flex items-center gap-2">
      <span
        aria-label="Active tenant"
        title={tenantId ?? undefined}
        className="max-w-32 truncate text-sm text-muted-foreground"
      >
        {shortTenant(tenantId)}
      </span>
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={() => {
          setError(null);
          setOpen(true);
        }}
        className="rounded-md border border-input px-3 py-1 text-sm"
      >
        Switch tenant
      </button>
      {open && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Switch tenant"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          onClick={() => setOpen(false)}
        >
          <form
            aria-label="Switch tenant"
            onSubmit={(event) => void onSwitch(event)}
            onClick={(event) => event.stopPropagation()}
            className="w-full max-w-sm rounded-lg border border-border bg-card p-4"
          >
            <h2 className="text-base font-semibold">Switch tenant</h2>
            {tenantsQuery.isPending && <p role="status">Loading memberships…</p>}
            {tenantsQuery.isError && (
              <div className="mt-3">
                <p role="alert" className="text-sm text-destructive">
                  Could not load your tenants.
                </p>
                <button
                  type="button"
                  onClick={() => void tenantsQuery.refetch()}
                  className="mt-2 rounded-md border border-input px-3 py-1.5 text-sm"
                >
                  Retry
                </button>
              </div>
            )}
            {tenantsQuery.data !== undefined && (
              <fieldset className="mt-3">
                <legend className="text-sm">Your tenants</legend>
                {memberships.length === 1 && (
                  <p className="mt-1 text-sm text-muted-foreground">This is your only tenant.</p>
                )}
                <div className="mt-2 flex flex-col gap-1">
                  {memberships.map((member) => (
                    <label
                      key={member.id}
                      className="flex cursor-pointer items-center gap-2 rounded-md border border-input px-3 py-2 text-sm"
                    >
                      <input
                        type="radio"
                        name="tenant"
                        value={member.id}
                        checked={selected === member.id}
                        disabled={pending || member.current}
                        onChange={() => setSelected(member.id)}
                      />
                      <span>
                        {member.name}{" "}
                        <span className="text-xs text-muted-foreground">({member.slug})</span>
                        {member.current && (
                          <span className="ml-1 text-xs text-muted-foreground">(current)</span>
                        )}
                      </span>
                    </label>
                  ))}
                </div>
              </fieldset>
            )}
            {error !== null && (
              <p role="alert" className="mt-2 text-sm text-destructive">
                {error}
              </p>
            )}
            <div className="mt-3 flex justify-end gap-2">
              <button
                type="button"
                disabled={pending}
                onClick={() => setOpen(false)}
                className="rounded-md border border-input px-3 py-1.5 text-sm"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={switchDisabled}
                className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50"
              >
                {pending ? "Switching…" : "Switch"}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
