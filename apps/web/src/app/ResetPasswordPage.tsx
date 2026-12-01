import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useI18n } from "@justerp/engine";
import { Button, buttonVariants, cn, Input, Label, toast } from "@justerp/ui";
import { KeyRound } from "lucide-react";
import { getAuthClient } from "./authClient.js";

/**
 * Choose a new password from a recovery email (public route, auth sidecar ticket).
 * The link carries a single-use token from the auth sidecar; following it
 * proves the address, and every existing session is signed out.
 */
export function ResetPasswordPage(): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const token = searchParams.get("token");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    if (token === null) return;
    if (password.length < 8) {
      setError(t("auth.reset.password_short"));
      return;
    }
    setPending(true);
    try {
      await getAuthClient().resetPassword(token, password);
      toast.success(t("auth.reset.done"));
      navigate("/login", { replace: true });
    } catch (caught) {
      setError(
        caught instanceof Error && caught.message !== "" ? caught.message : t("auth.reset.failed"),
      );
    } finally {
      setPending(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <section
        aria-label={t("auth.reset.title")}
        className="flex w-full max-w-sm flex-col gap-4 rounded-lg border border-border bg-card p-6"
      >
        <h1 className="text-xl font-semibold text-foreground">{t("auth.reset.title")}</h1>
        {token === null ? (
          <>
            <p role="alert" className="text-sm text-destructive">
              {t("auth.reset.invalid")}
            </p>
            <Link to="/login" className={cn(buttonVariants(), "min-h-[44px] w-full")}>
              {t("auth.reset.back")}
            </Link>
          </>
        ) : (
          <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-3">
            <Label htmlFor="reset-password">{t("auth.reset.password")}</Label>
            <Input
              id="reset-password"
              type="password"
              autoComplete="new-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
            {error !== null ? (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            ) : null}
            <Button type="submit" className="min-h-[44px]" disabled={pending}>
              <KeyRound className="size-4" aria-hidden="true" />
              {t("auth.reset.submit")}
            </Button>
          </form>
        )}
      </section>
    </main>
  );
}
