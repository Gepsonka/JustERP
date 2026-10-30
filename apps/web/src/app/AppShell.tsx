import { useEffect } from "react";
import type { JSX } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useUiStore } from "@justerp/engine";
import { useAuth } from "./auth.js";
import { CommandPalette } from "./CommandPalette.js";
import { TenantSwitcher } from "./TenantSwitcher.js";
import { useNavigation } from "../engine/navigation.js";

/**
 * Production app shell (`ARCHITECTURE.md` §17.1): header with command
 * palette, tenant switcher and sign-out; sidebar from
 * `GET /api/v1/meta/navigation`; main outlet; toasts. `Cmd/Ctrl+K` opens
 * the palette from anywhere inside the shell.
 */
export function AppShell(): JSX.Element {
  const { email, signOut } = useAuth();
  const navigate = useNavigate();
  const navigation = useNavigation();
  const toasts = useUiStore((state) => state.toasts);
  const dismissToast = useUiStore((state) => state.dismissToast);
  const setPaletteOpen = useUiStore((state) => state.setCommandPaletteOpen);

  useEffect(() => {
    function onKey(event: KeyboardEvent): void {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen(true);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setPaletteOpen]);

  async function onSignOut(): Promise<void> {
    await signOut();
    navigate("/login", { replace: true });
  }

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <header className="flex items-center justify-between gap-2 border-b border-border bg-card px-4 py-2">
        <span className="text-base font-semibold">JustERP</span>
        <div className="flex items-center gap-3">
          <button
            type="button"
            aria-label="Open command palette"
            onClick={() => setPaletteOpen(true)}
            className="hidden rounded-md border border-input px-3 py-1 text-sm text-muted-foreground sm:block"
          >
            Search or jump to… ⌘K
          </button>
          <TenantSwitcher />
          {email !== null && (
            <span className="text-sm text-muted-foreground" aria-label="Signed in as">
              {email}
            </span>
          )}
          <button
            type="button"
            onClick={() => void onSignOut()}
            className="rounded-md border border-input px-3 py-1 text-sm"
          >
            Sign out
          </button>
        </div>
      </header>
      <div className="flex flex-1 flex-col sm:flex-row">
        <nav
          aria-label="Primary"
          className="border-b border-border sm:w-56 sm:border-b-0 sm:border-r"
        >
          <NavigationBody
            status={navigation.isPending ? "loading" : navigation.isError ? "error" : "ready"}
            error={navigation.error instanceof Error ? navigation.error.message : null}
            sections={navigation.data?.sections ?? []}
            onRetry={() => void navigation.refetch()}
          />
        </nav>
        <main className="min-w-0 flex-1 p-4">
          <Outlet />
        </main>
      </div>
      <CommandPalette />
      <div
        aria-live="polite"
        className="pointer-events-none fixed bottom-4 right-4 flex flex-col gap-2"
      >
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role="status"
            className="pointer-events-auto flex items-center gap-2 rounded-md border border-border bg-card px-3 py-2 text-sm shadow-md"
          >
            <span>
              <strong>{toast.title}</strong>
              {toast.description !== undefined && ` — ${toast.description}`}
            </span>
            <button
              type="button"
              aria-label={`Dismiss ${toast.title}`}
              onClick={() => dismissToast(toast.id)}
              className="rounded-sm px-1 text-muted-foreground"
            >
              ×
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

interface NavigationBodyProps {
  status: "loading" | "error" | "ready";
  error: string | null;
  sections: { name: string; items: { path: string; label: string }[] }[];
  onRetry: () => void;
}

function NavigationBody({ status, error, sections, onRetry }: NavigationBodyProps): JSX.Element {
  if (status === "loading") {
    return (
      <p role="status" className="p-3 text-sm text-muted-foreground">
        Loading navigation…
      </p>
    );
  }
  // The 403 branch surfaces the server's `forbidden` title (notably which
  // role/permission is missing); the shell never renders an empty sidebar
  // for an error it could explain.
  if (status === "error") {
    return (
      <div role="alert" className="p-3 text-sm">
        <p>Could not load navigation.</p>
        {error !== null && <p className="text-muted-foreground">{error}</p>}
        <button
          type="button"
          onClick={onRetry}
          className="mt-2 rounded-md border border-input px-3 py-1"
        >
          Retry
        </button>
      </div>
    );
  }
  if (sections.length === 0) {
    return (
      <p role="status" className="p-3 text-sm text-muted-foreground">
        No navigation entries — enable a module for this tenant.
      </p>
    );
  }
  return (
    <ul className="flex flex-row gap-4 p-2 sm:flex-col sm:gap-1">
      {sections.map((section) => (
        <li key={section.name}>
          <p className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            {section.name}
          </p>
          <ul className="flex flex-row gap-1 sm:flex-col">
            {section.items.map((item) => (
              <li key={item.path}>
                <NavLink
                  to={item.path}
                  className={({ isActive }) =>
                    `block rounded-md px-3 py-2 text-sm ${isActive ? "bg-accent text-accent-foreground" : "hover:bg-muted"}`
                  }
                >
                  {item.label}
                </NavLink>
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ul>
  );
}
