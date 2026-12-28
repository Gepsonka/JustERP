import { ApiError, useI18n } from "@justerp/engine";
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
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, LogOut, Mail } from "lucide-react";
import { useState, type SyntheticEvent, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { getApi } from "../app/api.js";
import { useAuth } from "../app/auth.js";
import { getAuthClient } from "../app/authClient.js";
import { LanguageSwitcher } from "../i18n/LanguageSwitcher.js";

function useErrorMessage(): (caught: unknown) => string {
  const { t } = useI18n();
  return (caught: unknown) =>
    caught instanceof ApiError ? caught.message : t("profile.request_failed");
}

/** Self-service profile: name, language and time zone, email, sign-out. */
export function ProfilePage(): JSX.Element {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { t, language, roleLabel } = useI18n();
  const errorMessage = useErrorMessage();
  const { signOut } = useAuth();
  const [displayName, setDisplayName] = useState<string | null>(null);
  const [timeZone, setTimeZone] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);
  const [currentPassword, setCurrentPassword] = useState("");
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
      setTimeZone(profile.time_zone);
      toast.success(t("profile.saved"));
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
    },
    onError: (caught) => setProfileError(errorMessage(caught)),
  });

  const signOutEverywhere = useMutation({
    mutationFn: () => getApi().signOutEverywhere(),
    // Every session is already revoked by the sidecar; drop the local
    // session state too, then return to the sign-in page.
    onSuccess: () => {
      void signOut().finally(() => navigate("/login", { replace: true }));
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });

  if (profileQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("profile.loading")}
      </p>
    );
  }
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  if (profileQuery.isError || profileQuery.data === undefined) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {errorMessage(profileQuery.error)}
      </p>
    );
  }
  const profile = profileQuery.data;
  const name = displayName ?? profile.display_name ?? "";
  const tz = timeZone ?? profile.time_zone ?? "";

  function onProfileSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    setProfileError(null);
    saveProfile.mutate();
  }

  async function onPasswordSubmit(event: SyntheticEvent): Promise<void> {
    event.preventDefault();
    setPasswordIsError(false);
    setPasswordMessage(null);
    if (newPassword.length < 8) {
      setPasswordIsError(true);
      setPasswordMessage(t("profile.password_short"));
      return;
    }
    try {
      await getAuthClient().changePassword(currentPassword, newPassword);
      setPasswordMessage(t("profile.password_changed"));
      setCurrentPassword("");
      setNewPassword("");
    } catch (caught) {
      setPasswordIsError(true);
      setPasswordMessage(caught instanceof Error ? caught.message : t("profile.request_failed"));
    }
  }

  async function onEmailSubmit(event: SyntheticEvent): Promise<void> {
    event.preventDefault();
    setEmailIsError(false);
    setEmailMessage(null);
    try {
      await getAuthClient().changeEmail(newEmail.trim());
      setEmailMessage(t("profile.email_sent"));
      setNewEmail("");
    } catch (caught) {
      setEmailIsError(true);
      setEmailMessage(caught instanceof Error ? caught.message : t("profile.request_failed"));
    }
  }

  const lastSignIn =
    profile.last_sign_in_at !== null
      ? new Date(profile.last_sign_in_at).toLocaleString(language)
      : t("profile.last_sign_in_never");

  return (
    <div className="flex max-w-2xl flex-col gap-6">
      <div>
        <h1 className="text-xl font-semibold text-foreground">{t("profile.title")}</h1>
        <p className="text-sm text-muted-foreground">
          {profile.email ?? ""} · {profile.roles.map(roleLabel).join(", ")}
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>{t("profile.card_title")}</CardTitle>
          <CardDescription>{t("profile.card_description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={onProfileSubmit} className="flex flex-col gap-4">
            <div className="flex flex-col gap-1">
              <Label htmlFor="profile-name">{t("profile.name_label")}</Label>
              <Input
                id="profile-name"
                value={name}
                onChange={(event) => setDisplayName(event.target.value)}
                maxLength={200}
              />
            </div>
            <LanguageSwitcher id="profile-language" labelKey="profile.language_label" />
            <div className="flex flex-col gap-1">
              <Label htmlFor="profile-timezone">{t("profile.timezone_label")}</Label>
              <Input
                id="profile-timezone"
                value={tz}
                onChange={(event) => setTimeZone(event.target.value)}
                maxLength={64}
              />
            </div>
            {profileError !== null ? (
              <p role="alert" className="text-sm text-destructive">
                {profileError}
              </p>
            ) : null}
            <div>
              <Button type="submit" disabled={saveProfile.isPending} className="min-h-[44px]">
                {t("profile.save")}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t("profile.password_title")}</CardTitle>
          <CardDescription>{t("profile.password_description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onPasswordSubmit(event)} className="flex flex-col gap-2">
            <Label htmlFor="profile-current-password">{t("profile.current_password")}</Label>
            <Input
              id="profile-current-password"
              type="password"
              autoComplete="current-password"
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
            />
            <Label htmlFor="profile-password">{t("profile.new_password")}</Label>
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
                {t("profile.change")}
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
          <CardTitle>{t("profile.email_title")}</CardTitle>
          <CardDescription>{t("profile.email_description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onEmailSubmit(event)} className="flex flex-col gap-2">
            <Label htmlFor="profile-email">{t("profile.new_email")}</Label>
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
                {t("profile.change")}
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
          <CardTitle>{t("profile.sessions_title")}</CardTitle>
          <CardDescription>{t("profile.last_sign_in", { when: lastSignIn })}</CardDescription>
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
            {t("profile.sign_out_everywhere")}
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
