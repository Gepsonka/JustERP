import {
  ApiError,
  formatDateTime,
  useI18n,
  useIsTenantAdmin,
  type Invitation,
  type UserAssignables,
} from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Checkbox,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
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
import { MailPlus, Search, UserPlus } from "lucide-react";
import { useState, type SyntheticEvent, type JSX } from "react";
import { Link } from "react-router-dom";
import { getApi } from "../app/api.js";

function useErrorMessage(): (caught: unknown) => string {
  const { t } = useI18n();
  return (caught: unknown): string =>
    caught instanceof ApiError ? caught.message : t("users.list.request_failed");
}

/** Tenant Admin member directory with search, filters and the invite dialog. */
export function UsersPage(): JSX.Element {
  const { t, language, roleLabel } = useI18n();
  const errorMessage = useErrorMessage();
  const isTenantAdmin = useIsTenantAdmin();
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [status, setStatus] = useState<"active" | "inactive" | "all">("all");
  const [inviteOpen, setInviteOpen] = useState(false);
  const [invitationFilter, setInvitationFilter] = useState<
    "pending" | "accepted" | "revoked" | "expired" | undefined
  >(undefined);

  const usersQuery = useQuery({
    queryKey: ["users", appliedSearch, status],
    queryFn: () =>
      getApi().listUsers({
        search: appliedSearch === "" ? undefined : appliedSearch,
        status,
        limit: 200,
      }),
    enabled: isTenantAdmin,
  });
  const invitationsQuery = useQuery({
    queryKey: ["invitations", invitationFilter],
    queryFn: () => getApi().listInvitations({ status: invitationFilter }),
    enabled: isTenantAdmin,
  });

  if (!isTenantAdmin) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("users.list.needs_admin")}
      </p>
    );
  }

  function onSearchSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    setAppliedSearch(search.trim());
  }

  const users = usersQuery.data?.users ?? [];
  const invitations = invitationsQuery.data?.invitations ?? [];

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-foreground">{t("users.list.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("users.list.subtitle")}</p>
        </div>
        <Dialog open={inviteOpen} onOpenChange={setInviteOpen}>
          <DialogTrigger asChild>
            <Button className="min-h-[44px]">
              <UserPlus className="size-4" aria-hidden="true" />
              {t("users.list.invite_button")}
            </Button>
          </DialogTrigger>
          <DialogContent aria-label={t("users.list.invite_title")}>
            <InviteForm
              onDone={() => {
                setInviteOpen(false);
                void queryClient.invalidateQueries({ queryKey: ["users"] });
                void queryClient.invalidateQueries({ queryKey: ["invitations"] });
              }}
            />
          </DialogContent>
        </Dialog>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>{t("users.list.members_title")}</CardTitle>
          <CardDescription>
            {t("users.list.members_count", { count: usersQuery.data?.total ?? 0 })}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <form onSubmit={onSearchSubmit} className="flex flex-wrap items-end gap-2">
            <div className="flex min-w-52 flex-1 flex-col gap-1">
              <Label htmlFor="users-search">{t("users.list.search_label")}</Label>
              <div className="relative">
                <Search
                  className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <Input
                  id="users-search"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder={t("users.list.search_placeholder")}
                  className="ps-9"
                />
              </div>
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="users-status">{t("users.list.status_label")}</Label>
              <Select value={status} onValueChange={(value) => setStatus(value as typeof status)}>
                <SelectTrigger id="users-status" className="min-h-[44px] w-36">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{t("users.list.status_all")}</SelectItem>
                  <SelectItem value="active">{t("users.list.status_active")}</SelectItem>
                  <SelectItem value="inactive">{t("users.list.status_inactive")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <Button type="submit" variant="secondary" className="min-h-[44px]">
              Apply
            </Button>
          </form>

          {usersQuery.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              {t("users.list.loading_members")}
            </p>
          ) : usersQuery.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(usersQuery.error)}
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("users.list.col_name")}</TableHead>
                  <TableHead>{t("users.list.col_roles")}</TableHead>
                  <TableHead>{t("users.list.col_last_signin")}</TableHead>
                  <TableHead>{t("users.list.col_status")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {users.map((user) => (
                  <TableRow key={user.id}>
                    <TableCell>
                      <Link
                        to={`/app/admin/users/${user.id}`}
                        className="font-medium text-primary underline-offset-4 hover:underline"
                      >
                        {user.display_name ?? user.email ?? user.id}
                      </Link>
                      {user.display_name !== null &&
                      user.email !== null &&
                      user.email !== user.display_name ? (
                        <span className="block text-xs text-muted-foreground">{user.email}</span>
                      ) : null}
                    </TableCell>
                    <TableCell>
                      <span className="flex flex-wrap gap-1">
                        {user.roles.map((role) => (
                          <Badge key={role} variant="secondary">
                            {roleLabel(role)}
                          </Badge>
                        ))}
                        {user.user_type === "portal" ? (
                          <Badge variant="outline">{user.user_type}</Badge>
                        ) : null}
                      </span>
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">
                      {user.last_sign_in_at !== null
                        ? formatDateTime(user.last_sign_in_at, language)
                        : t("users.list.never")}
                    </TableCell>
                    <TableCell>
                      {user.is_active ? (
                        <Badge variant="default">{t("users.list.active")}</Badge>
                      ) : (
                        <Badge variant="destructive">{t("users.list.inactive")}</Badge>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
                {users.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={4} className="text-sm text-muted-foreground">
                      {t("users.list.no_members")}
                    </TableCell>
                  </TableRow>
                ) : null}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t("users.list.invitations_title")}</CardTitle>
          <CardDescription>{t("users.list.invitations_hint")}</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <Label htmlFor="invitations-status">{t("users.list.show_label")}</Label>
            <Select
              value={invitationFilter ?? "pending"}
              onValueChange={(value) =>
                setInvitationFilter(value as NonNullable<typeof invitationFilter>)
              }
            >
              <SelectTrigger id="invitations-status" className="min-h-[44px] w-44">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="pending">{t("users.list.filter_pending")}</SelectItem>
                <SelectItem value="accepted">{t("users.list.filter_accepted")}</SelectItem>
                <SelectItem value="revoked">{t("users.list.filter_revoked")}</SelectItem>
                <SelectItem value="expired">{t("users.list.filter_expired")}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {invitationsQuery.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              {t("users.list.loading_invitations")}
            </p>
          ) : invitationsQuery.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(invitationsQuery.error)}
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("users.list.col_email")}</TableHead>
                  <TableHead>{t("users.list.col_roles")}</TableHead>
                  <TableHead>{t("users.list.col_status")}</TableHead>
                  <TableHead>
                    <span className="sr-only">{t("access.roles.col_actions")}</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {invitations.map((invitation) => (
                  <InvitationRow key={invitation.id} invitation={invitation} />
                ))}
                {invitations.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={4} className="text-sm text-muted-foreground">
                      {t("users.list.no_invitations")}
                    </TableCell>
                  </TableRow>
                ) : null}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function InvitationRow({ invitation }: { invitation: Invitation }): JSX.Element {
  const { t, roleLabel } = useI18n();
  const errorMessage = useErrorMessage();
  const queryClient = useQueryClient();
  const resend = useMutation({
    mutationFn: () => getApi().resendInvitation(invitation.id),
    onSuccess: () => {
      toast.success(t("users.list.resent"));
      void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const revoke = useMutation({
    mutationFn: () => getApi().revokeInvitation(invitation.id),
    onSuccess: () => {
      toast.success(t("users.list.revoked"));
      void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  return (
    <TableRow>
      <TableCell className="font-medium">{invitation.email}</TableCell>
      <TableCell>
        <span className="flex flex-wrap gap-1">
          {invitation.role_names.map((role) => (
            <Badge key={role} variant="secondary">
              {roleLabel(role)}
            </Badge>
          ))}
          {invitation.role_profile_name !== null ? (
            <Badge variant="outline">{invitation.role_profile_name}</Badge>
          ) : null}
        </span>
      </TableCell>
      <TableCell>
        <Badge variant={invitation.status === "pending" ? "default" : "secondary"}>
          {invitation.status}
        </Badge>
      </TableCell>
      <TableCell>
        {invitation.status === "pending" ? (
          <span className="flex gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              className="min-h-[44px]"
              disabled={resend.isPending}
              onClick={() => resend.mutate()}
            >
              <MailPlus className="size-4" aria-hidden="true" />
              Resend
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              className="min-h-[44px]"
              disabled={revoke.isPending}
              onClick={() => revoke.mutate()}
            >
              Revoke
            </Button>
          </span>
        ) : null}
      </TableCell>
    </TableRow>
  );
}

function InviteForm({ onDone }: { onDone: () => void }): JSX.Element {
  const { t, roleLabel } = useI18n();
  const errorMessage = useErrorMessage();
  const [email, setEmail] = useState("");
  const [roleIds, setRoleIds] = useState<string[]>([]);
  const [roleProfileId, setRoleProfileId] = useState<string>("");
  const [userType, setUserType] = useState("system");
  const [error, setError] = useState<string | null>(null);

  const assignablesQuery = useQuery({
    queryKey: ["assignables"],
    queryFn: () => getApi().listAssignables(),
  });
  const invite = useMutation({
    mutationFn: () =>
      getApi().inviteUser({
        email: email.trim(),
        role_ids: roleIds,
        role_profile_id: roleProfileId === "" ? null : roleProfileId,
        user_type: userType,
      }),
    onSuccess: (invitation) => {
      if (invitation.email_sent) {
        toast.success(t("users.list.sent_to", { email: invitation.email }));
      } else {
        toast.warning(t("users.list.stored_no_mail"));
      }
      onDone();
    },
    onError: (caught) => setError(errorMessage(caught)),
  });

  const assignables: UserAssignables | undefined = assignablesQuery.data;

  function toggleRole(id: string, checked: boolean): void {
    setRoleIds((current) => (checked ? [...current, id] : current.filter((item) => item !== id)));
  }

  function onSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    setError(null);
    if (roleIds.length === 0 && roleProfileId === "") {
      setError(t("users.list.choose_role"));
      return;
    }
    invite.mutate();
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{t("users.list.invite_title")}</DialogTitle>
        <DialogDescription>{t("users.list.invite_hint")}</DialogDescription>
      </DialogHeader>
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <div className="flex flex-col gap-1">
          <Label htmlFor="invite-email">{t("users.list.email_label")}</Label>
          <Input
            id="invite-email"
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>
        <fieldset className="flex flex-col gap-2">
          <legend className="text-sm font-medium text-foreground">
            {t("users.list.col_roles")}
          </legend>
          {assignablesQuery.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              {t("users.list.loading_roles")}
            </p>
          ) : (
            (assignables?.roles ?? []).map((role) => (
              <label key={role.id} className="flex min-h-[44px] items-center gap-2 text-sm">
                <Checkbox
                  checked={roleIds.includes(role.id)}
                  onCheckedChange={(checked) => toggleRole(role.id, checked === true)}
                  aria-label={roleLabel(role.name)}
                />
                {roleLabel(role.name)}
              </label>
            ))
          )}
        </fieldset>
        <div className="flex flex-col gap-1">
          <Label htmlFor="invite-profile">{t("users.list.profile_label")}</Label>
          <Select value={roleProfileId} onValueChange={setRoleProfileId}>
            <SelectTrigger id="invite-profile" className="min-h-[44px]">
              <SelectValue placeholder={t("users.list.no_profile")} />
            </SelectTrigger>
            <SelectContent>
              {(assignables?.role_profiles ?? []).map((profile) => (
                <SelectItem key={profile.id} value={profile.id}>
                  {profile.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="invite-type">{t("users.list.type_label")}</Label>
          <Select value={userType} onValueChange={setUserType}>
            <SelectTrigger id="invite-type" className="min-h-[44px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="system">{t("users.list.type_system")}</SelectItem>
              <SelectItem value="portal">{t("users.list.type_portal")}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        {error !== null ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}
        <DialogFooter>
          <Button type="submit" disabled={invite.isPending} className="min-h-[44px]">
            {t("users.list.send_invite")}
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
