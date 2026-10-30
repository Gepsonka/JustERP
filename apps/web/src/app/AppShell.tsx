import type { JSX } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useUiStore } from "@justerp/engine";
import { useAuth } from "./auth.js";
import { TEMP_ENTITY_LIST } from "../engine/entities.js";

function entityLabel(entity: string): string {
  const [, name] = entity.split(".");
  return name ?? entity;
}

/** Minimal v0 shell: header with sign-out, sidebar over the temp entity list. */
export function AppShell(): JSX.Element {
  const { email, signOut } = useAuth();
  const navigate = useNavigate();
  const toasts = useUiStore((state) => state.toasts);
  const dismissToast = useUiStore((state) => state.dismissToast);

  async function onSignOut(): Promise<void> {
    await signOut();
    navigate("/login", { replace: true });
  }

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <header className="flex items-center justify-between border-b border-border bg-card px-4 py-2">
        <span className="text-base font-semibold">JustERP</span>
        <div className="flex items-center gap-3">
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
          aria-label="Entities"
          className="border-b border-border sm:w-48 sm:border-b-0 sm:border-r"
        >
          <ul className="flex flex-row gap-1 p-2 sm:flex-col">
            {TEMP_ENTITY_LIST.map((entity) => (
              <li key={entity}>
                <NavLink
                  to={`/app/${entity}`}
                  className={({ isActive }) =>
                    `block rounded-md px-3 py-2 text-sm ${isActive ? "bg-accent text-accent-foreground" : "hover:bg-muted"}`
                  }
                >
                  {entityLabel(entity)}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
        <main className="min-w-0 flex-1 p-4">
          <Outlet />
        </main>
      </div>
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
