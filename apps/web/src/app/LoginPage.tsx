import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "./auth.js";

interface LocationState {
  from?: string;
}

/** Email + password sign-in. */
export function LoginPage(): JSX.Element {
  const { status, signIn } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  if (status === "signed-in") {
    return <Navigate to="/app/crm.Customer" replace />;
  }

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    setPending(true);
    try {
      await signIn(email.trim(), password);
      const from = (location.state as LocationState | null)?.from ?? "/app/crm.Customer";
      navigate(from, { replace: true });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Sign-in failed.");
    } finally {
      setPending(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <section
        aria-label="Sign in"
        className="w-full max-w-sm rounded-lg border border-border bg-card p-6"
      >
        <h1 className="text-xl font-semibold text-foreground">Sign in to JustERP</h1>
        <form onSubmit={(event) => void onSubmit(event)} className="mt-4 flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-sm text-foreground">
            Email
            <input
              type="email"
              autoComplete="email"
              required
              value={email}
              disabled={pending || status === "loading"}
              onChange={(event) => setEmail(event.target.value)}
              className="rounded-md border border-input bg-background px-3 py-2 text-foreground"
            />
          </label>
          <label className="flex flex-col gap-1 text-sm text-foreground">
            Password
            <input
              type="password"
              autoComplete="current-password"
              required
              value={password}
              disabled={pending || status === "loading"}
              onChange={(event) => setPassword(event.target.value)}
              className="rounded-md border border-input bg-background px-3 py-2 text-foreground"
            />
          </label>
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <button
            type="submit"
            disabled={pending || status === "loading"}
            className="rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
          >
            {pending ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </section>
    </main>
  );
}
