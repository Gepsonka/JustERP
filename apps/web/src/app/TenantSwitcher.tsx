import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, useSessionStore, useUiStore } from "@justerp/engine";
import { getApi } from "./api.js";
import { refreshSessionAfterSwitch } from "./auth.js";

/**
 * Tenant switcher (`ARCHITECTURE.md` §15.1, §17.1). Shows the active tenant
 * and opens a dialog to switch: `POST /session/switch-tenant`, then a
 * Supabase `refreshSession()` so the next JWT carries the new `tenant_id`
 * claim, then the query cache is cleared so no row from the previous tenant
 * survives the switch. A 401 means \"not a member of that tenant\" and never
 * signs the still-valid session out (see `ApiClient.switchTenant`).
 */
export function TenantSwitcher(): JSX.Element {
  const tenantId = useSessionStore((state) => state.tenantId);
  const pushToast = useUiStore((state) => state.pushToast);
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [target, setTarget] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  function shortTenant(id: string | null): string {
    if (id === null || id === "") return "No tenant";
    return id.length > 13 ? `${id.slice(0, 8)}…` : id;
  }

  async function onSwitch(event: FormEvent): Promise<void> {
    event.preventDefault();
    const next = target.trim();
    if (next === "" || pending) return;
    setError(null);
    setPending(true);
    try {
      await getApi().switchTenant(next);
      await refreshSessionAfterSwitch();
      // Tenant-scoped caches must not leak across tenants: drop everything
      // and let the mounted queries (navigation, lists, documents) refetch
      // under the new tenant.
      queryClient.clear();
      setTarget("");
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
            <p className="mt-1 text-sm text-muted-foreground">
              Active tenant: <span className="font-mono text-xs">{tenantId ?? "none"}</span>
            </p>
            <label className="mt-3 flex flex-col gap-1 text-sm">
              Target tenant ID
              <input
                type="text"
                required
                value={target}
                disabled={pending}
                placeholder="Tenant UUID"
                onChange={(event) => setTarget(event.target.value)}
                className="rounded-md border border-input bg-background px-3 py-2 font-mono text-xs"
              />
            </label>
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
                disabled={pending || target.trim() === ""}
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
