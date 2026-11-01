import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useParams } from "react-router-dom";
import { ApiError, useIsTenantAdmin, type TenantUser } from "@justerp/engine";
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
import { ArrowLeft, KeyRound, LogOut, MonitorSmartphone, UserMinus, UserX } from "lucide-react";
import { getApi } from "../app/api.js";

function errorMessage(caught: unknown): string {
  return caught instanceof ApiError ? caught.message : "Request failed.";
}

/** Tenant Admin detail for one member: roles, sessions, lifecycle actions. */
export function UserDetailPage(): JSX.Element {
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
        User management needs the Tenant Admin role.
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
          Users
        </Button>
        <div>
          <h1 className="text-xl font-semibold text-foreground">
            {user.display_name ?? user.email ?? user.id}
          </h1>
          <p className="text-sm text-muted-foreground">{user.email ?? ""}</p>
        </div>
        <span className="ml-auto">
          {user.is_active ? (
            <Badge variant="default">Active</Badge>
          ) : (
            <Badge variant="destructive">Inactive</Badge>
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
      toast.success("Member updated.");
      onSaved();
    },
    onError: (caught) => setError(errorMessage(caught)),
  });

  function onSubmit(event: FormEvent): void {
    event.preventDefault();
    setError(null);
    save.mutate();
  }

  const roles = assignablesQuery.data?.roles ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Roles and profile</CardTitle>
        <CardDescription>
          Direct roles, user type and display name. Profile assignments stay untouched unless
          changed below.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={onSubmit} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <Label htmlFor="member-name">Display name</Label>
            <Input
              id="member-name"
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
              maxLength={200}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="member-type">User type</Label>
            <Select value={userType} onValueChange={setUserType}>
              <SelectTrigger id="member-type" className="min-h-[44px] max-w-64">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="system">System user</SelectItem>
                <SelectItem value="portal">Portal user</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium text-foreground">Direct roles</legend>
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
                  aria-label={role.name}
                />
                {role.name}
              </label>
            ))}
          </fieldset>
          <p className="text-sm text-muted-foreground">
            {`Effective roles: ${user.roles.join(", ") || "none"} · Profiles: ${
              [...user.role_profiles, ...user.module_profiles].join(", ") || "none"
            } · Last sign-in: ${
              user.last_sign_in_at !== null
                ? new Date(user.last_sign_in_at).toLocaleString()
                : "never"
            }`}
          </p>
          {error !== null ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : null}
          <div>
            <Button type="submit" disabled={save.isPending} className="min-h-[44px]">
              Save changes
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
  const sessionsQuery = useQuery({
    queryKey: ["user-sessions", user.id],
    queryFn: () => getApi().listUserSessions(user.id),
  });
  const signOut = useMutation({
    mutationFn: () => getApi().signOutUser(user.id),
    onSuccess: (result) => {
      toast.success(`Signed out everywhere (${result.revoked} sessions revoked).`);
      onChanged();
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const forceReset = useMutation({
    mutationFn: () => getApi().forcePasswordReset(user.id),
    onSuccess: () => toast.success("Password-recovery email sent."),
    onError: (caught) => toast.error(errorMessage(caught)),
  });

  const sessions = sessionsQuery.data?.sessions ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Sessions</CardTitle>
        <CardDescription>
          Active sessions with device facts. Per-session sign-out is not possible in this Supabase
          version — sign out everywhere instead.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {sessionsQuery.isPending ? (
          <p role="status" className="text-sm text-muted-foreground">
            Loading sessions…
          </p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Device</TableHead>
                <TableHead>IP</TableHead>
                <TableHead>Last active</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sessions.map((session) => (
                <TableRow key={session.session_id}>
                  <TableCell>
                    <span className="flex items-center gap-2">
                      <MonitorSmartphone className="size-4" aria-hidden="true" />
                      {session.user_agent ?? "Unknown device"}
                    </span>
                  </TableCell>
                  <TableCell>{session.ip ?? "—"}</TableCell>
                  <TableCell>
                    {session.refreshed_at !== null
                      ? new Date(session.refreshed_at).toLocaleString()
                      : "—"}
                  </TableCell>
                </TableRow>
              ))}
              {sessions.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={3} className="text-sm text-muted-foreground">
                    No active sessions.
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
            Sign out everywhere
          </Button>
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px]"
            disabled={forceReset.isPending || user.email === null}
            onClick={() => forceReset.mutate()}
          >
            <KeyRound className="size-4" aria-hidden="true" />
            Force password reset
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
  const navigate = useNavigate();
  const deactivate = useMutation({
    mutationFn: () => getApi().deactivateUser(user.id),
    onSuccess: () => {
      toast.success("Member deactivated — access stops immediately.");
      onChanged();
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const reactivate = useMutation({
    mutationFn: () => getApi().reactivateUser(user.id),
    onSuccess: () => {
      toast.success("Member reactivated.");
      onChanged();
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });
  const remove = useMutation({
    mutationFn: () => getApi().removeUser(user.id),
    onSuccess: () => {
      toast.success("Membership removed (history kept).");
      navigate("/app/admin/users");
    },
    onError: (caught) => toast.error(errorMessage(caught)),
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle>Access</CardTitle>
        <CardDescription>
          Deactivation stops the token on the next request and revokes sessions; it keeps history
          and is reversible. The last administrator cannot be deactivated or removed.
        </CardDescription>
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
            <AlertDialogContent aria-label="Confirm deactivation">
              <AlertDialogHeader>
                <AlertDialogTitle>Deactivate this member?</AlertDialogTitle>
                <AlertDialogDescription>
                  Their token stops working on the next request and every session is revoked.
                  History is kept.
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel className="min-h-[44px]">Cancel</AlertDialogCancel>
                <AlertDialogAction className="min-h-[44px]" onClick={() => deactivate.mutate()}>
                  Deactivate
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
          <AlertDialogContent aria-label="Confirm removal">
            <AlertDialogHeader>
              <AlertDialogTitle>Remove this membership?</AlertDialogTitle>
              <AlertDialogDescription>
                Roles and profile assignments are deleted and sessions are revoked; the membership
                row stays as history.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel className="min-h-[44px]">Cancel</AlertDialogCancel>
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
