import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { ApiError } from "@justerp/engine";
import {
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Input,
  Label,
  toast,
} from "@justerp/ui";
import { KeyRound, LogOut, Mail } from "lucide-react";
import { getApi } from "../app/api.js";
import { getSupabase } from "../app/supabaseClient.js";

function errorMessage(caught: unknown): string {
  return caught instanceof ApiError ? caught.message : "Request failed.";
}

/** Self-service profile: name, language and time zone, email, sign-out. */
export function ProfilePage(): JSX.Element {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [displayName, setDisplayName] = useState<string | null>(null);
  const [language, setLanguage] = useState<string | null>(null);
  const [timeZone, setTimeZone] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);
  const [newPassword, setNewPassword] = useState("");
  const [passwordMessage, setPasswordMessage] = useState<string | null>(null);
  const [passwordIsError, setPasswordIsError] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [emailMessage, setEmailMessage] = useState<string | null>(null);
  const [emailIsError, setEmailIsError] = useState(false);

  const profileQuery = useQuery({
    queryKey: ["profile"],
    queryFn: () => getApi().getProfile(),
  });

  const saveProfile = useMutation({
    mutationFn: () =>
      getApi().updateProfile({
        display_name: displayName,
        language,
        time_zone: timeZone,
      }),
    onSuccess: (profile) => {
      setDisplayName(profile.display_name);
      setLanguage(profile.language);
      setTimeZone(profile.time_zone);
      toast.success("Profile saved.");
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
    },
    onError: (caught) => setProfileError(errorMessage(caught)),
  });

  const signOutEverywhere = useMutation({
    mutationFn: () => getApi().signOutEverywhere(),
    onSuccess: () => {
      void getSupabase()
        .auth.signOut({ scope: "global" })
        .finally(() => navigate("/login", { replace: true }));
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });

  if (profileQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading your profile…
      </p>
    );
  }
  if (profileQuery.isError || profileQuery.data === undefined) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {errorMessage(profileQuery.error)}
      </p>
    );
  }
  const profile = profileQuery.data;
  const name = displayName ?? profile.display_name ?? "";
  const lang = language ?? profile.language ?? "";
  const tz = timeZone ?? profile.time_zone ?? "";

  function onProfileSubmit(event: FormEvent): void {
    event.preventDefault();
    setProfileError(null);
    saveProfile.mutate();
  }

  async function onPasswordSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setPasswordIsError(false);
    setPasswordMessage(null);
    if (newPassword.length < 8) {
      setPasswordIsError(true);
      setPasswordMessage("Use at least 8 characters.");
      return;
    }
    const { error } = await getSupabase().auth.updateUser({ password: newPassword });
    if (error !== null) {
      setPasswordIsError(true);
      setPasswordMessage(error.message);
    } else {
      setPasswordMessage("Password changed.");
      setNewPassword("");
    }
  }

  async function onEmailSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setEmailIsError(false);
    setEmailMessage(null);
    const { error } = await getSupabase().auth.updateUser({ email: newEmail.trim() });
    if (error !== null) {
      setEmailIsError(true);
      setEmailMessage(error.message);
    } else {
      setEmailMessage(
        "Confirmation sent — check both inboxes, then sign in again with the new address.",
      );
      setNewEmail("");
    }
  }

  return (
    <div className="flex max-w-2xl flex-col gap-6">
      <div>
        <h1 className="text-xl font-semibold text-foreground">Your profile</h1>
        <p className="text-sm text-muted-foreground">
          {profile.email ?? ""} · {profile.roles.join(", ")}
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Profile</CardTitle>
          <CardDescription>Display name, language and time zone.</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={onProfileSubmit} className="flex flex-col gap-4">
            <div className="flex flex-col gap-1">
              <Label htmlFor="profile-name">Display name</Label>
              <Input
                id="profile-name"
                value={name}
                onChange={(event) => setDisplayName(event.target.value)}
                maxLength={200}
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="profile-language">Language (BCP-47, e.g. en, de-AT)</Label>
              <Input
                id="profile-language"
                value={lang}
                onChange={(event) => setLanguage(event.target.value)}
                maxLength={16}
                placeholder="en"
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="profile-timezone">Time zone (IANA, e.g. Europe/Vienna)</Label>
              <Input
                id="profile-timezone"
                value={tz}
                onChange={(event) => setTimeZone(event.target.value)}
                maxLength={64}
                placeholder="Europe/Vienna"
              />
            </div>
            {profileError !== null ? (
              <p role="alert" className="text-sm text-destructive">
                {profileError}
              </p>
            ) : null}
            <div>
              <Button type="submit" disabled={saveProfile.isPending} className="min-h-[44px]">
                Save profile
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Password</CardTitle>
          <CardDescription>Changed through Supabase Auth directly.</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onPasswordSubmit(event)} className="flex flex-col gap-2">
            <Label htmlFor="profile-password">New password</Label>
            <div className="flex gap-2">
              <Input
                id="profile-password"
                type="password"
                autoComplete="new-password"
                value={newPassword}
                onChange={(event) => setNewPassword(event.target.value)}
              />
              <Button type="submit" variant="secondary" className="min-h-[44px]">
                <KeyRound className="size-4" aria-hidden="true" />
                Change
              </Button>
            </div>
            {passwordMessage !== null ? (
              <p
                role={passwordIsError ? "alert" : "status"}
                className="text-sm text-muted-foreground"
              >
                {passwordMessage}
              </p>
            ) : null}
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Email</CardTitle>
          <CardDescription>
            Changing the email uses Supabase&apos;s confirmation flow.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onEmailSubmit(event)} className="flex flex-col gap-2">
            <Label htmlFor="profile-email">New email</Label>
            <div className="flex gap-2">
              <Input
                id="profile-email"
                type="email"
                autoComplete="email"
                value={newEmail}
                onChange={(event) => setNewEmail(event.target.value)}
              />
              <Button type="submit" variant="secondary" className="min-h-[44px]">
                <Mail className="size-4" aria-hidden="true" />
                Change
              </Button>
            </div>
            {emailMessage !== null ? (
              <p role={emailIsError ? "alert" : "status"} className="text-sm text-muted-foreground">
                {emailMessage}
              </p>
            ) : null}
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Sessions</CardTitle>
          <CardDescription>
            Last sign-in:{" "}
            {profile.last_sign_in_at !== null
              ? new Date(profile.last_sign_in_at).toLocaleString()
              : "never"}
            .
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Button
            type="button"
            variant="destructive"
            className="min-h-[44px]"
            disabled={signOutEverywhere.isPending}
            onClick={() => signOutEverywhere.mutate()}
          >
            <LogOut className="size-4" aria-hidden="true" />
            Sign out everywhere
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
