import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiError, useIsTenantAdmin, type Invitation, type UserAssignables } from "@justerp/engine";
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
import { MailPlus, Search, UserPlus } from "lucide-react";
import { getApi } from "../app/api.js";

function errorMessage(caught: unknown): string {
  return caught instanceof ApiError ? caught.message : "Request failed.";
}

/** Tenant Admin member directory with search, filters and the invite dialog. */
export function UsersPage(): JSX.Element {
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
        User management needs the Tenant Admin role.
      </p>
    );
  }

  function onSearchSubmit(event: FormEvent): void {
    event.preventDefault();
    setAppliedSearch(search.trim());
  }

  const users = usersQuery.data?.users ?? [];
  const invitations = invitationsQuery.data?.invitations ?? [];

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-foreground">Users</h1>
          <p className="text-sm text-muted-foreground">
            Invite colleagues, manage roles and deactivate access.
          </p>
        </div>
        <Dialog open={inviteOpen} onOpenChange={setInviteOpen}>
          <DialogTrigger asChild>
            <Button className="min-h-[44px]">
              <UserPlus className="size-4" aria-hidden="true" />
              Invite user
            </Button>
          </DialogTrigger>
          <DialogContent aria-label="Invite user">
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
          <CardTitle>Members</CardTitle>
          <CardDescription>{usersQuery.data?.total ?? 0} members in this tenant.</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <form onSubmit={onSearchSubmit} className="flex flex-wrap items-end gap-2">
            <div className="flex min-w-52 flex-1 flex-col gap-1">
              <Label htmlFor="users-search">Search</Label>
              <div className="relative">
                <Search
                  className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <Input
                  id="users-search"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Name or email"
                  className="pl-9"
                />
              </div>
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="users-status">Status</Label>
              <Select value={status} onValueChange={(value) => setStatus(value as typeof status)}>
                <SelectTrigger id="users-status" className="min-h-[44px] w-36">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All</SelectItem>
                  <SelectItem value="active">Active</SelectItem>
                  <SelectItem value="inactive">Inactive</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <Button type="submit" variant="secondary" className="min-h-[44px]">
              Apply
            </Button>
          </form>

          {usersQuery.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              Loading members…
            </p>
          ) : usersQuery.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(usersQuery.error)}
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Roles</TableHead>
                  <TableHead>Last sign-in</TableHead>
                  <TableHead>Status</TableHead>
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
                            {role}
                          </Badge>
                        ))}
                        {user.user_type === "portal" ? (
                          <Badge variant="outline">portal</Badge>
                        ) : null}
                      </span>
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">
                      {user.last_sign_in_at !== null
                        ? new Date(user.last_sign_in_at).toLocaleString()
                        : "Never"}
                    </TableCell>
                    <TableCell>
                      {user.is_active ? (
                        <Badge variant="default">Active</Badge>
                      ) : (
                        <Badge variant="destructive">Inactive</Badge>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
                {users.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={4} className="text-sm text-muted-foreground">
                      No members match.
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
          <CardTitle>Invitations</CardTitle>
          <CardDescription>
            Outstanding invites carry the tenant and the initial roles.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <Label htmlFor="invitations-status">Show</Label>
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
                <SelectItem value="pending">Pending</SelectItem>
                <SelectItem value="accepted">Accepted</SelectItem>
                <SelectItem value="revoked">Revoked</SelectItem>
                <SelectItem value="expired">Expired</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {invitationsQuery.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              Loading invitations…
            </p>
          ) : invitationsQuery.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(invitationsQuery.error)}
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Email</TableHead>
                  <TableHead>Roles</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>
                    <span className="sr-only">Actions</span>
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
                      No invitations.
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
  const queryClient = useQueryClient();
  const resend = useMutation({
    mutationFn: () => getApi().resendInvitation(invitation.id),
    onSuccess: () => {
      toast.success("Invitation resent.");
      void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const revoke = useMutation({
    mutationFn: () => getApi().revokeInvitation(invitation.id),
    onSuccess: () => {
      toast.success("Invitation revoked.");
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
              {role}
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
        toast.success(`Invitation sent to ${invitation.email}.`);
      } else {
        toast.warning(
          `Invitation stored, but no email went out (no mail server). The invitee still accepts from the accept page.`,
        );
      }
      onDone();
    },
    onError: (caught) => setError(errorMessage(caught)),
  });

  const assignables: UserAssignables | undefined = assignablesQuery.data;

  function toggleRole(id: string, checked: boolean): void {
    setRoleIds((current) => (checked ? [...current, id] : current.filter((item) => item !== id)));
  }

  function onSubmit(event: FormEvent): void {
    event.preventDefault();
    setError(null);
    if (roleIds.length === 0 && roleProfileId === "") {
      setError("Choose at least one role or a role profile.");
      return;
    }
    invite.mutate();
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Invite user</DialogTitle>
        <DialogDescription>
          The colleague gets an email and joins this tenant with the roles below.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <div className="flex flex-col gap-1">
          <Label htmlFor="invite-email">Email</Label>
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
          <legend className="text-sm font-medium text-foreground">Roles</legend>
          {assignablesQuery.isPending ? (
            <p role="status" className="text-sm text-muted-foreground">
              Loading roles…
            </p>
          ) : (
            (assignables?.roles ?? []).map((role) => (
              <label key={role.id} className="flex min-h-[44px] items-center gap-2 text-sm">
                <Checkbox
                  checked={roleIds.includes(role.id)}
                  onCheckedChange={(checked) => toggleRole(role.id, checked === true)}
                  aria-label={role.name}
                />
                {role.name}
              </label>
            ))
          )}
        </fieldset>
        <div className="flex flex-col gap-1">
          <Label htmlFor="invite-profile">Role profile (optional)</Label>
          <Select value={roleProfileId} onValueChange={setRoleProfileId}>
            <SelectTrigger id="invite-profile" className="min-h-[44px]">
              <SelectValue placeholder="No profile" />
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
          <Label htmlFor="invite-type">User type</Label>
          <Select value={userType} onValueChange={setUserType}>
            <SelectTrigger id="invite-type" className="min-h-[44px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="system">System user</SelectItem>
              <SelectItem value="portal">Portal user</SelectItem>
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
            Send invite
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}
