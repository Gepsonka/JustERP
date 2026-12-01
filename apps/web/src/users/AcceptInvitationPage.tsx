import {
  ApiError,
  formatDateTime,
  formatList,
  useI18n,
  useSessionStore,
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
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { getApi } from "../app/api.js";
import { refreshAccessToken } from "../app/auth.js";
import { getAuthClient, type AuthUser } from "../app/authClient.js";

function useErrorMessage(): (caught: unknown) => string {
  const { t } = useI18n();
  return (caught: unknown): string =>
    caught instanceof ApiError ? caught.message : t("users.accept.request_failed");
}

/**
 * Accept an invitation (public route, user management and auth sidecar tickets). The invitee
 * arrives from the invitation email with a set-password token: they choose
 * a password (which proves they own the address) and are signed in. An
 * existing user invited to another tenant signs in normally instead. The
 * page then lists their pending invitations by verified email and joins
 * the chosen tenant.
 */
export function AcceptInvitationPage(): JSX.Element {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [searchParams] = useSearchParams();
  const token = searchParams.get("token");
  const [session, setSession] = useState<boolean | null>(null);

  useEffect(() => {
    let cancelled = false;
    getAuthClient()
      .getUser()
      .then(async (user) => {
        if (user !== null) await mirrorTokenFor(user);
        if (!cancelled) setSession(user !== null);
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

  if (session === null) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background px-4">
        <p role="status" className="text-sm text-muted-foreground">
          {t("users.accept.checking")}
        </p>
      </main>
    );
  }

  if (!session && token !== null) {
    return <SetPasswordForm token={token} onSignedIn={() => setSession(true)} />;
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
                  // The next token carries the joined tenant (core.token_claims).
                  void refreshAccessToken().then(() => navigate("/", { replace: true }));
                }}
              />
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}

/**
 * Mirror the invitee's access token into the session store for the
 * invitation endpoints (a brand-new invitee has no tenant yet, so the
 * shell's `/me` sync does not apply).
 */
async function mirrorTokenFor(user: AuthUser): Promise<void> {
  const { token } = await getAuthClient().accessToken();
  const state = useSessionStore.getState();
  if (state.accessToken !== null && state.userId === user.id) return;
  state.setSession({ tenantId: "", userId: user.id, email: user.email, accessToken: token });
}

/** First visit from the invitation email: choose a password, then sign in. */
function SetPasswordForm({
  token,
  onSignedIn,
}: {
  token: string;
  onSignedIn: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  const setPasswordMutation = useMutation({
    mutationFn: async () => {
      const client = getAuthClient();
      await client.resetPassword(token, password);
      await mirrorTokenFor(await client.signIn(email.trim(), password));
    },
    onSuccess: () => {
      toast.success(t("users.accept.password_set"));
      onSignedIn();
    },
    onError: (caught) =>
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("users.accept.password_failed"),
      ),
  });

  function onSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    setError(null);
    if (password.length < 8) {
      setError(t("users.accept.password_short"));
      return;
    }
    setPasswordMutation.mutate();
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <section
        aria-label={t("users.accept.section_label")}
        className="flex w-full max-w-sm flex-col gap-4 rounded-lg border border-border bg-card p-6"
      >
        <div>
          <h1 className="text-xl font-semibold text-foreground">{t("users.accept.title")}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{t("users.accept.password_hint")}</p>
        </div>
        <form onSubmit={onSubmit} className="flex flex-col gap-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor="accept-email">{t("users.accept.email_label")}</Label>
            <Input
              id="accept-email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="accept-password">{t("users.accept.password_label")}</Label>
            <Input
              id="accept-password"
              type="password"
              autoComplete="new-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder={t("users.accept.password_placeholder")}
            />
          </div>
          {error !== null ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : null}
          <Button type="submit" className="min-h-[44px]" disabled={setPasswordMutation.isPending}>
            <KeyRound className="size-4" aria-hidden="true" />
            {t("users.accept.set_password")}
          </Button>
        </form>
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
