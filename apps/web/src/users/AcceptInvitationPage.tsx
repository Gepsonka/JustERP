import { useEffect, useState } from "react";
import type { FormEvent, JSX } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, type PendingInvitation } from "@justerp/engine";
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
import { Check, KeyRound } from "lucide-react";
import { getApi } from "../app/api.js";
import { getSupabase } from "../app/supabaseClient.js";

function errorMessage(caught: unknown): string {
  return caught instanceof ApiError ? caught.message : "Request failed.";
}

/**
 * Accept an invitation (public route for the user-management ticket). The invitee arrives here
 * from the Supabase invite email already signed in (or signs in first);
 * the page lists their pending invitations by verified email, optionally
 * sets a password, and joins the chosen tenant.
 */
export function AcceptInvitationPage(): JSX.Element {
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
      toast.success("Password set.");
      setPassword("");
    },
    onError: (caught) =>
      setPasswordError(caught instanceof Error ? caught.message : "Could not set the password."),
  });

  if (session === null) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background px-4">
        <p role="status" className="text-sm text-muted-foreground">
          Checking your invitation…
        </p>
      </main>
    );
  }

  if (session === false) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background px-4">
        <section
          aria-label="Sign in required"
          className="w-full max-w-sm rounded-lg border border-border bg-card p-6"
        >
          <h1 className="text-xl font-semibold text-foreground">Accept your invitation</h1>
          <p className="mt-2 text-sm text-muted-foreground">
            Sign in first — use the link from your invitation email, or your existing account for a
            second tenant.
          </p>
          <Link
            to="/login?next=/accept-invitation"
            className={cn(buttonVariants(), "mt-4 min-h-[44px] w-full")}
          >
            Sign in
          </Link>
        </section>
      </main>
    );
  }

  function onPasswordSubmit(event: FormEvent): void {
    event.preventDefault();
    setPasswordError(null);
    if (password.length < 8) {
      setPasswordError("Use at least 8 characters.");
      return;
    }
    setPasswordMutation.mutate();
  }

  const invitations = invitationsQuery.data ?? [];
  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <section
        aria-label="Accept invitation"
        className="flex w-full max-w-md flex-col gap-6 rounded-lg border border-border bg-card p-6"
      >
        <div>
          <h1 className="text-xl font-semibold text-foreground">Accept your invitation</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Join a tenant with the roles your admin chose.
          </p>
        </div>

        <form onSubmit={onPasswordSubmit} className="flex flex-col gap-2">
          <Label htmlFor="accept-password">Set a password (optional)</Label>
          <div className="flex gap-2">
            <Input
              id="accept-password"
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="New password"
            />
            <Button
              type="submit"
              variant="secondary"
              className="min-h-[44px]"
              disabled={setPasswordMutation.isPending}
            >
              <KeyRound className="size-4" aria-hidden="true" />
              Set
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
            Loading your invitations…
          </p>
        ) : invitationsQuery.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {errorMessage(invitationsQuery.error)}
          </p>
        ) : invitations.length === 0 ? (
          <p role="status" className="text-sm text-muted-foreground">
            No pending invitations for your address.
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
  const accept = useMutation({
    mutationFn: () => getApi().acceptInvitation(invitation.invitation_id),
    onSuccess: () => {
      toast.success(`Joined ${invitation.tenant_name}.`);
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
            Roles: {invitation.roles.join(", ") || "none"}
            {invitation.role_profile_name !== null
              ? ` · Profile: ${invitation.role_profile_name}`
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
            Accept and join
          </Button>
          <p className="mt-2 text-xs text-muted-foreground">
            Expires{" "}
            {invitation.expires_at !== null
              ? new Date(invitation.expires_at).toLocaleString()
              : "soon"}{" "}
            · <Badge variant="outline">{invitation.user_type}</Badge>
          </p>
        </CardContent>
      </Card>
    </li>
  );
}
