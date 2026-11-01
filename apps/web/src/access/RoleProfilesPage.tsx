import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { ApiError, type AccessRole, type RoleProfile } from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Checkbox,
  ConfirmDialog,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
} from "@justerp/ui";
import { Pencil, Plus, Trash2, UserMinus, UserPlus } from "lucide-react";
import { UserPicker } from "./UserPicker.js";
import {
  useAccessRoles,
  useAssignRoleProfile,
  useCreateRoleProfile,
  useDeleteRoleProfile,
  useRoleProfile,
  useRoleProfiles,
  useUnassignRoleProfile,
  useUpdateRoleProfile,
} from "./useAccess.js";

function ProfileDialog({
  profile,
  roles,
  open,
  onOpenChange,
}: {
  profile: RoleProfile | null;
  roles: AccessRole[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): JSX.Element {
  const createProfile = useCreateRoleProfile();
  const updateProfile = useUpdateRoleProfile();
  const [name, setName] = useState(profile?.name ?? "");
  const [description, setDescription] = useState(profile?.description ?? "");
  const [selected, setSelected] = useState<string[]>(profile?.roles ?? []);
  const [error, setError] = useState<string | null>(null);
  const pending = createProfile.isPending || updateProfile.isPending;

  function toggle(role: string): void {
    setSelected((current) =>
      current.includes(role) ? current.filter((item) => item !== role) : [...current, role],
    );
  }

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    try {
      if (profile === null) {
        await createProfile.mutateAsync({
          name: name.trim(),
          description: description.trim() === "" ? null : description.trim(),
          roles: selected,
        });
      } else {
        await updateProfile.mutateAsync({
          id: profile.id,
          name: name.trim(),
          description: description.trim() === "" ? null : description.trim(),
          roles: selected,
        });
      }
      onOpenChange(false);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Saving failed.");
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label={profile === null ? "Create role profile" : "Edit role profile"}>
        <DialogHeader>
          <DialogTitle>
            {profile === null ? "Create role profile" : `Edit ${profile.name}`}
          </DialogTitle>
          <DialogDescription>
            Assigning this profile keeps every member&apos;s roles in sync when the bundle changes.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="profile-name">Name</Label>
            <Input
              id="profile-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Warehouse Staff"
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="profile-description">Description</Label>
            <Input
              id="profile-description"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="What this bundle is for"
            />
          </div>
          <fieldset className="flex flex-col gap-1">
            <legend className="text-sm font-medium">Roles in this bundle</legend>
            {roles.map((role) => (
              <label
                key={role.id}
                htmlFor={`profile-role-${role.id}`}
                className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
              >
                <Checkbox
                  id={`profile-role-${role.id}`}
                  checked={selected.includes(role.name)}
                  onCheckedChange={() => toggle(role.name)}
                />
                {role.name}
                {role.standard && (
                  <Badge variant="secondary" className="ml-1">
                    Standard
                  </Badge>
                )}
              </label>
            ))}
          </fieldset>
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={pending || name.trim() === ""}>
              {pending ? "Saving…" : profile === null ? "Create profile" : "Save profile"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ProfileDetail({ profileId }: { profileId: string }): JSX.Element {
  const detailQuery = useRoleProfile(profileId);
  const assign = useAssignRoleProfile(profileId);
  const unassign = useUnassignRoleProfile(profileId);

  if (detailQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading profile…
      </p>
    );
  }
  if (detailQuery.isError || detailQuery.data === undefined) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Could not load the profile.{" "}
        <Button variant="outline" size="sm" onClick={() => void detailQuery.refetch()}>
          Retry
        </Button>
      </p>
    );
  }
  const profile = detailQuery.data;
  const memberIds = (profile.members ?? []).map((member) => member.id);
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap gap-1.5" aria-label={`Roles in ${profile.name}`}>
        {profile.roles.length === 0 && (
          <span className="text-sm text-muted-foreground">No roles in this bundle yet.</span>
        )}
        {profile.roles.map((role) => (
          <Badge key={role} variant="secondary">
            {role}
          </Badge>
        ))}
      </div>
      <h3 className="text-sm font-medium">Assigned members ({profile.member_count})</h3>
      {(profile.members ?? []).length === 0 ? (
        <p className="text-sm text-muted-foreground">Nobody is assigned yet.</p>
      ) : (
        <ul className="flex flex-col gap-1" aria-label="Assigned members">
          {(profile.members ?? []).map((member) => (
            <li
              key={member.id}
              className="flex min-h-[44px] items-center justify-between gap-2 rounded-md border px-3"
            >
              <span className="min-w-0 flex-1 truncate text-sm">{member.label}</span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label={`Unassign ${member.label}`}
                disabled={unassign.isPending}
                onClick={() => unassign.mutate(member.id)}
              >
                <UserMinus className="size-4" aria-hidden="true" />
                Unassign
              </Button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-col gap-1.5 rounded-md border p-3">
        <p className="flex items-center gap-1.5 text-sm font-medium">
          <UserPlus className="size-4" aria-hidden="true" />
          Assign a member
        </p>
        <UserPicker
          id={`assign-${profileId}`}
          label="Member to assign"
          excludeIds={memberIds}
          disabled={assign.isPending}
          onPick={(member) => assign.mutate(member.id)}
        />
      </div>
    </div>
  );
}

/**
 * Role Profile editor (issue #92, slice 2): named role bundles with a
 * live count of assigned members; editing the bundle re-syncs every
 * member's roles through the profile trigger.
 */
export function RoleProfilesPage(): JSX.Element {
  const profilesQuery = useRoleProfiles();
  const rolesQuery = useAccessRoles();
  const deleteProfile = useDeleteRoleProfile();
  const [dialog, setDialog] = useState<{ profile: RoleProfile | null; open: boolean }>({
    profile: null,
    open: false,
  });
  const [confirmDelete, setConfirmDelete] = useState<RoleProfile | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  if (profilesQuery.isPending || rolesQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading role profiles…
      </p>
    );
  }
  if (profilesQuery.isError || rolesQuery.isError) {
    const forbidden =
      (profilesQuery.error instanceof ApiError && profilesQuery.error.isForbidden()) ||
      (rolesQuery.error instanceof ApiError && rolesQuery.error.isForbidden());
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden ? "Role profiles need an admin role." : "Could not load role profiles."}{" "}
        <Button variant="outline" size="sm" onClick={() => void profilesQuery.refetch()}>
          Retry
        </Button>
      </p>
    );
  }

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 space-y-0">
        <div>
          <CardTitle>Role profiles</CardTitle>
          <CardDescription>
            {profilesQuery.data.length} profiles. Changing a bundle updates every assigned
            member&apos;s roles.
          </CardDescription>
        </div>
        <Button
          size="sm"
          onClick={() => setDialog({ profile: null, open: true })}
          aria-label="Create role profile"
        >
          <Plus className="size-4" aria-hidden="true" />
          New profile
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {profilesQuery.data.length === 0 && (
          <p className="text-sm text-muted-foreground">
            No profiles yet — bundle the roles one team needs, then assign its members.
          </p>
        )}
        {profilesQuery.data.map((profile) => (
          <section
            key={profile.id}
            aria-label={`Role profile ${profile.name}`}
            className="flex flex-col gap-2 rounded-lg border p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="min-w-0 flex-1 text-sm font-semibold">{profile.name}</h2>
              <Badge variant="outline" aria-label={`${profile.member_count} assigned members`}>
                {profile.member_count} members
              </Badge>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-expanded={expanded === profile.id}
                onClick={() =>
                  setExpanded((current) => (current === profile.id ? null : profile.id))
                }
              >
                {expanded === profile.id ? "Hide" : "Manage"}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Edit ${profile.name}`}
                onClick={() => setDialog({ profile, open: true })}
              >
                <Pencil className="size-4" aria-hidden="true" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Delete ${profile.name}`}
                onClick={() => setConfirmDelete(profile)}
              >
                <Trash2 className="size-4" aria-hidden="true" />
              </Button>
            </div>
            {profile.description && (
              <p className="text-xs text-muted-foreground">{profile.description}</p>
            )}
            {expanded === profile.id && <ProfileDetail profileId={profile.id} />}
          </section>
        ))}
      </CardContent>
      <ProfileDialog
        key={dialog.profile?.id ?? "new"}
        profile={dialog.profile}
        roles={rolesQuery.data}
        open={dialog.open}
        onOpenChange={(open) => setDialog({ profile: open ? dialog.profile : null, open })}
      />
      <ConfirmDialog
        open={confirmDelete !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmDelete(null);
        }}
        title={`Delete ${confirmDelete?.name ?? "profile"}?`}
        description="Synced role grants go with it; direct grants stay. This cannot be undone."
        confirmLabel="Delete profile"
        onConfirm={() => {
          if (confirmDelete !== null) deleteProfile.mutate(confirmDelete.id);
        }}
      />
    </Card>
  );
}
