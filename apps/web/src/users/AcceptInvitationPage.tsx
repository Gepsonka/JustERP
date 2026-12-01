import {
  ApiError,
  formatDateTime,
  formatList,
  useI18n,
  type PendingInvitation,
} from "@justerp/engine";
import {
  Badge,
  Button,
  buttonVariants,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  cn,
  Input,
  Label,
  toast,
} from "@justerp/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, KeyRound } from "lucide-react";
import { useEffect, useState, type SyntheticEvent, type JSX } from "react";
import { Link, useNavigate } from "react-router-dom";
import { getApi } from "../app/api.js";
import { getSupabase } from "../app/supabaseClient.js";

function useErrorMessage(): (caught: unknown) => string {
  const { t } = useI18n();
  return (caught: unknown): string =>
    caught instanceof ApiError ? caught.message : t("users.accept.request_failed");
}

/**
 * Accept an invitation (public route for the user-management ticket). The invitee arrives here
 * from the Supabase invite email already signed in (or signs in first);
 * the page lists their pending invitations by verified email, optionally
 * sets a password, and joins the chosen tenant.
 */
export function AcceptInvitationPage(): JSX.Element {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [session, setSession] = useState<boolean | null>(null);
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getSupabase()
      .auth.getSession()
      .then(({ data }) => {
        if (!cancelled) setSession(data.session !== null);
      })
      .catch(() => {
        if (!cancelled) setSession(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const invitationsQuery = useQuery({
    queryKey: ["my-invitations"],
    queryFn: () => getApi().listMyInvitations(),
    enabled: session === true,
    retry: false,
  });

  const setPasswordMutation = useMutation({
    mutationFn: async () => {
      const { error } = await getSupabase().auth.updateUser({ password });
      if (error !== null) throw new Error(error.message);
    },
    onSuccess: () => {
      toast.success(t("users.accept.password_set"));
      setPassword("");
    },
    onError: (caught) =>
      setPasswordError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("users.accept.password_failed"),
      ),
  });

  if (session === null) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background px-4">
        <p role="status" className="text-sm text-muted-foreground">
          {t("users.accept.checking")}
        </p>
      </main>
    );
  }

  if (!session) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background px-4">
        <section
          aria-label={t("users.accept.signin_label")}
          className="w-full max-w-sm rounded-lg border border-border bg-card p-6"
        >
          <h1 className="text-xl font-semibold text-foreground">{t("users.accept.title")}</h1>
          <p className="mt-2 text-sm text-muted-foreground">{t("users.accept.signin_hint")}</p>
          <Link
            to="/login?next=/accept-invitation"
            className={cn(buttonVariants(), "mt-4 min-h-[44px] w-full")}
          >
            {t("users.accept.signin")}
          </Link>
        </section>
      </main>
    );
  }

  function onPasswordSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    setPasswordError(null);
    if (password.length < 8) {
      setPasswordError(t("users.accept.password_short"));
      return;
    }
    setPasswordMutation.mutate();
  }

  const invitations = invitationsQuery.data ?? [];
  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <section
        aria-label={t("users.accept.section_label")}
        className="flex w-full max-w-md flex-col gap-6 rounded-lg border border-border bg-card p-6"
      >
        <div>
          <h1 className="text-xl font-semibold text-foreground">{t("users.accept.title")}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{t("users.accept.subtitle")}</p>
        </div>

        <form onSubmit={onPasswordSubmit} className="flex flex-col gap-2">
          <Label htmlFor="accept-password">{t("users.accept.password_label")}</Label>
          <div className="flex gap-2">
            <Input
              id="accept-password"
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder={t("users.accept.password_placeholder")}
            />
            <Button
              type="submit"
              variant="secondary"
              className="min-h-[44px]"
              disabled={setPasswordMutation.isPending}
            >
              <KeyRound className="size-4" aria-hidden="true" />
              {t("users.accept.set_password")}
            </Button>
          </div>
          {passwordError !== null ? (
            <p role="alert" className="text-sm text-destructive">
              {passwordError}
            </p>
          ) : null}
        </form>

        {invitationsQuery.isPending ? (
          <p role="status" className="text-sm text-muted-foreground">
            {t("users.accept.loading")}
          </p>
        ) : invitationsQuery.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {errorMessage(invitationsQuery.error)}
          </p>
        ) : invitations.length === 0 ? (
          <p role="status" className="text-sm text-muted-foreground">
            {t("users.accept.empty")}
          </p>
        ) : (
          <ul className="flex flex-col gap-3">
            {invitations.map((invitation) => (
              <InvitationItem
                key={invitation.invitation_id}
                invitation={invitation}
                onAccepted={() => {
                  void queryClient.invalidateQueries({ queryKey: ["my-invitations"] });
                  void getSupabase()
                    .auth.refreshSession()
                    .then(() => navigate("/", { replace: true }));
                }}
              />
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}

function InvitationItem({
  invitation,
  onAccepted,
}: {
  invitation: PendingInvitation;
  onAccepted: () => void;
}): JSX.Element {
  const { t, language } = useI18n();
  const errorMessage = useErrorMessage();
  const accept = useMutation({
    mutationFn: () => getApi().acceptInvitation(invitation.invitation_id),
    onSuccess: () => {
      toast.success(t("users.accept.joined", { tenant: invitation.tenant_name }));
      onAccepted();
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  return (
    <li>
      <Card>
        <CardHeader>
          <CardTitle>{invitation.tenant_name}</CardTitle>
          <CardDescription>
            {t("users.accept.roles", {
              roles: invitation.roles.length
                ? formatList(invitation.roles, language)
                : t("users.accept.roles_none"),
            })}
            {invitation.role_profile_name !== null
              ? // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
                t("users.accept.profile_suffix", { profile: invitation.role_profile_name ?? "" })
              : null}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Button
            type="button"
            className="min-h-[44px] w-full"
            disabled={accept.isPending}
            onClick={() => accept.mutate()}
          >
            <Check className="size-4" aria-hidden="true" />
            {t("users.accept.accept_join")}
          </Button>
          <p className="mt-2 text-xs text-muted-foreground">
            {t("users.accept.expires")}{" "}
            {invitation.expires_at !== null
              ? formatDateTime(invitation.expires_at, language)
              : t("users.accept.expires_soon")}{" "}
            · <Badge variant="outline">{invitation.user_type}</Badge>
          </p>
        </CardContent>
      </Card>
    </li>
  );
}
