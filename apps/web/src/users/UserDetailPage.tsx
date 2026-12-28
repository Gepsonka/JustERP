import {
  ApiError,
  formatDateTime,
  formatList,
  useI18n,
  useIsTenantAdmin,
  type TenantUser,
} from "@justerp/engine";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Checkbox,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  toast,
} from "@justerp/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, KeyRound, LogOut, MonitorSmartphone, UserMinus, UserX } from "lucide-react";
import { useState, type SyntheticEvent, type JSX } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { getApi } from "../app/api.js";

function useErrorMessage(): (caught: unknown) => string {
  const { t } = useI18n();
  return (caught: unknown): string =>
    caught instanceof ApiError ? caught.message : t("users.detail.request_failed");
}

/** Tenant Admin detail for one member: roles, sessions, lifecycle actions. */
export function UserDetailPage(): JSX.Element {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const isTenantAdmin = useIsTenantAdmin();
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const userQuery = useQuery({
    queryKey: ["user", id],
    queryFn: () => getApi().getUser(id ?? ""),
    enabled: isTenantAdmin && id !== undefined,
  });
  const refresh = (): void => {
    void queryClient.invalidateQueries({ queryKey: ["user", id] });
    void queryClient.invalidateQueries({ queryKey: ["users"] });
    void queryClient.invalidateQueries({ queryKey: ["user-sessions", id] });
  };

  if (!isTenantAdmin) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("users.list.needs_admin")}
      </p>
    );
  }
  if (id === undefined) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Missing user id.
      </p>
    );
  }
  if (userQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading member…
      </p>
    );
  }
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  if (userQuery.isError || userQuery.data === undefined) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {errorMessage(userQuery.error)}
      </p>
    );
  }
  const user = userQuery.data;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center gap-3">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          className="min-h-[44px]"
          onClick={() => navigate("/app/admin/users")}
        >
          <ArrowLeft className="size-4" aria-hidden="true" />
          {t("users.detail.back")}
        </Button>
        <div>
          <h1 className="text-xl font-semibold text-foreground">
            {user.display_name ?? user.email ?? user.id}
          </h1>
          <p className="text-sm text-muted-foreground">{user.email ?? ""}</p>
        </div>
        <span className="ms-auto">
          {user.is_active ? (
            <Badge variant="default">{t("users.list.active")}</Badge>
          ) : (
            <Badge variant="destructive">{t("users.list.inactive")}</Badge>
          )}
        </span>
      </div>

      <EditMemberCard user={user} onSaved={refresh} />
      <SessionsCard user={user} onChanged={refresh} />
      <DangerZoneCard user={user} onChanged={refresh} />
    </div>
  );
}

function EditMemberCard({ user, onSaved }: { user: TenantUser; onSaved: () => void }): JSX.Element {
  const { t, language, roleLabel } = useI18n();
  const errorMessage = useErrorMessage();
  const assignablesQuery = useQuery({
    queryKey: ["assignables"],
    queryFn: () => getApi().listAssignables(),
  });
  const [displayName, setDisplayName] = useState(user.display_name ?? "");
  const [userType, setUserType] = useState(user.user_type);
  const [roleIds, setRoleIds] = useState<string[]>(user.role_ids);
  const [error, setError] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: () =>
      getApi().updateUser(user.id, {
        display_name: displayName.trim() === "" ? null : displayName.trim(),
        user_type: userType,
        role_ids: roleIds,
      }),
    onSuccess: () => {
      toast.success(t("users.detail.updated"));
      onSaved();
    },
    onError: (caught) => setError(errorMessage(caught)),
  });

  function onSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    setError(null);
    save.mutate();
  }

  const roles = assignablesQuery.data?.roles ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("users.detail.roles_title")}</CardTitle>
        <CardDescription>{t("users.detail.roles_hint")}</CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={onSubmit} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <Label htmlFor="member-name">{t("users.detail.name_label")}</Label>
            <Input
              id="member-name"
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
              maxLength={200}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="member-type">{t("users.detail.type_label")}</Label>
            <Select value={userType} onValueChange={setUserType}>
              <SelectTrigger id="member-type" className="min-h-[44px] max-w-64">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="system">{t("users.list.type_system")}</SelectItem>
                <SelectItem value="portal">{t("users.list.type_portal")}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium text-foreground">
              {t("users.detail.direct_roles")}
            </legend>
            {roles.map((role) => (
              <label key={role.id} className="flex min-h-[44px] items-center gap-2 text-sm">
                <Checkbox
                  checked={roleIds.includes(role.id)}
                  onCheckedChange={(checked) =>
                    setRoleIds((current) =>
                      checked === true
                        ? [...current, role.id]
                        : current.filter((item) => item !== role.id),
                    )
                  }
                  aria-label={roleLabel(role.name)}
                />
                {roleLabel(role.name)}
              </label>
            ))}
          </fieldset>
          <p className="text-sm text-muted-foreground">
            {t("users.detail.effective", {
              roles:
                user.roles.length > 0
                  ? formatList(user.roles.map(roleLabel), language)
                  : t("users.detail.none"),
              profiles:
                [...user.role_profiles, ...user.module_profiles].length > 0
                  ? formatList([...user.role_profiles, ...user.module_profiles], language)
                  : t("users.detail.none"),
              when:
                user.last_sign_in_at !== null
                  ? formatDateTime(user.last_sign_in_at, language)
                  : t("users.detail.never"),
            })}
          </p>
          {error !== null ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : null}
          <div>
            <Button type="submit" disabled={save.isPending} className="min-h-[44px]">
              {t("users.detail.save")}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function SessionsCard({
  user,
  onChanged,
}: {
  user: TenantUser;
  onChanged: () => void;
}): JSX.Element {
  const { t, language } = useI18n();
  const errorMessage = useErrorMessage();
  const sessionsQuery = useQuery({
    queryKey: ["user-sessions", user.id],
    queryFn: () => getApi().listUserSessions(user.id),
  });
  const signOut = useMutation({
    mutationFn: () => getApi().signOutUser(user.id),
    onSuccess: (result) => {
      toast.success(t("users.detail.signed_out", { count: result.revoked }));
      onChanged();
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const forceReset = useMutation({
    mutationFn: () => getApi().forcePasswordReset(user.id),
    onSuccess: () => toast.success(t("users.detail.recovery_sent")),
    onError: (caught) => toast.error(errorMessage(caught)),
  });

  const sessions = sessionsQuery.data?.sessions ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("users.detail.sessions_title")}</CardTitle>
        <CardDescription>{t("users.detail.sessions_hint")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {sessionsQuery.isPending ? (
          <p role="status" className="text-sm text-muted-foreground">
            {t("users.detail.loading_sessions")}
          </p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("users.detail.col_device")}</TableHead>
                <TableHead>{t("users.detail.col_ip")}</TableHead>
                <TableHead>{t("users.detail.col_last_active")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sessions.map((session) => (
                <TableRow key={session.session_id}>
                  <TableCell>
                    <span className="flex items-center gap-2">
                      <MonitorSmartphone className="size-4" aria-hidden="true" />
                      {session.user_agent ?? t("users.detail.unknown_device")}
                    </span>
                  </TableCell>
                  <TableCell>{session.ip ?? "—"}</TableCell>
                  <TableCell>
                    {session.refreshed_at !== null
                      ? formatDateTime(session.refreshed_at, language)
                      : t("users.detail.dash")}
                  </TableCell>
                </TableRow>
              ))}
              {sessions.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={3} className="text-sm text-muted-foreground">
                    {t("users.detail.no_sessions")}
                  </TableCell>
                </TableRow>
              ) : null}
            </TableBody>
          </Table>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px]"
            disabled={signOut.isPending}
            onClick={() => signOut.mutate()}
          >
            <LogOut className="size-4" aria-hidden="true" />
            {t("users.detail.sign_out_everywhere")}
          </Button>
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px]"
            disabled={forceReset.isPending || user.email === null}
            onClick={() => forceReset.mutate()}
          >
            <KeyRound className="size-4" aria-hidden="true" />
            {t("users.detail.force_reset")}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function DangerZoneCard({
  user,
  onChanged,
}: {
  user: TenantUser;
  onChanged: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const navigate = useNavigate();
  const deactivate = useMutation({
    mutationFn: () => getApi().deactivateUser(user.id),
    onSuccess: () => {
      toast.success(t("users.detail.deactivated"));
      onChanged();
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const reactivate = useMutation({
    mutationFn: () => getApi().reactivateUser(user.id),
    onSuccess: () => {
      toast.success(t("users.detail.reactivated"));
      onChanged();
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const remove = useMutation({
    mutationFn: () => getApi().removeUser(user.id),
    onSuccess: () => {
      toast.success(t("users.detail.removed"));
      void navigate("/app/admin/users");
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("users.detail.access_title")}</CardTitle>
        <CardDescription>{t("users.detail.access_hint")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-wrap gap-2">
        {user.is_active ? (
          <AlertDialog>
            <AlertDialogTrigger asChild>
              <Button type="button" variant="destructive" className="min-h-[44px]">
                <UserX className="size-4" aria-hidden="true" />
                Deactivate
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent aria-label={t("users.detail.deactivate_label")}>
              <AlertDialogHeader>
                <AlertDialogTitle>{t("users.detail.deactivate_title")}</AlertDialogTitle>
                <AlertDialogDescription>{t("users.detail.deactivate_hint")}</AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel className="min-h-[44px]">
                  {t("access.common.cancel")}
                </AlertDialogCancel>
                <AlertDialogAction className="min-h-[44px]" onClick={() => deactivate.mutate()}>
                  {t("users.detail.deactivate")}
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        ) : (
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px]"
            disabled={reactivate.isPending}
            onClick={() => reactivate.mutate()}
          >
            Reactivate
          </Button>
        )}
        <AlertDialog>
          <AlertDialogTrigger asChild>
            <Button type="button" variant="destructive" className="min-h-[44px]">
              <UserMinus className="size-4" aria-hidden="true" />
              Remove membership
            </Button>
          </AlertDialogTrigger>
          <AlertDialogContent aria-label={t("users.detail.remove_label")}>
            <AlertDialogHeader>
              <AlertDialogTitle>{t("users.detail.remove_title")}</AlertDialogTitle>
              <AlertDialogDescription>{t("users.detail.remove_hint")}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel className="min-h-[44px]">
                {t("access.common.cancel")}
              </AlertDialogCancel>
              <AlertDialogAction className="min-h-[44px]" onClick={() => remove.mutate()}>
                Remove
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </CardContent>
    </Card>
  );
}
