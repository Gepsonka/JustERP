import { useI18n } from "@justerp/engine";
import { useState, type SyntheticEvent, type JSX } from "react";
import { Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { LanguageSwitcher } from "../i18n/LanguageSwitcher.js";
import { DEFAULT_AFTER_LOGIN, safeNextPath } from "./api.js";
import { useAuth } from "./auth.js";
import { isUnanswered, useSessionProblem } from "./session.js";
import { SignOutNotice } from "./SignOutNotice.js";

interface LocationState {
  from?: string;
}

/** Destination after sign-in: guard state, then `?next=`, then the default. */
export function afterLoginPath(state: LocationState | null, next: string | null): string {
  // The guard's path is what the address bar said, so it is checked like `?next=`: one that
  // starts with two slashes is no route, and going there breaks the page.
  return safeNextPath(state?.from ?? null) ?? safeNextPath(next) ?? DEFAULT_AFTER_LOGIN;
}

/** Email + password sign-in. */
export function LoginPage(): JSX.Element {
  const { status, signIn } = useAuth();
  const problem = useSessionProblem();
  const { t } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const from = afterLoginPath(location.state as LocationState | null, searchParams.get("next"));

  // Also without a company that lets them in: the app says what to do about it.
  if (status === "signed-in" || problem === "no_tenant" || problem === "suspended") {
    return <Navigate to={from} replace />;
  }

  async function onSubmit(event: SyntheticEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    setPending(true);
    try {
      await signIn(email.trim(), password);
      void navigate(from, { replace: true });
    } catch (caught) {
      setError(
        isUnanswered(caught)
          ? t("auth.session.unavailable_request")
          : caught instanceof Error
            ? caught.message
            : t("auth.sign_in.failed"),
      );
    } finally {
      setPending(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <section
        aria-label={t("auth.sign_in.submit")}
        className="w-full max-w-sm rounded-lg border border-border bg-card p-6"
      >
        <h1 className="text-xl font-semibold text-foreground">{t("auth.sign_in.title")}</h1>
        <SignOutNotice />
        <form onSubmit={(event) => void onSubmit(event)} className="mt-4 flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-sm text-foreground">
            {t("auth.sign_in.email")}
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
            {t("auth.sign_in.password")}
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
            {pending ? t("auth.sign_in.pending") : t("auth.sign_in.submit")}
          </button>
          <LanguageSwitcher id="login-language" />
        </form>
      </section>
    </main>
  );
}
