import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { ApiError, type ModuleProfile } from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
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
import { EyeOff, Pencil, Plus, Trash2, UserMinus, UserPlus } from "lucide-react";
import { useModuleCatalog } from "../catalog/useModules.js";
import { UserPicker } from "./UserPicker.js";
import {
  useAssignModuleProfile,
  useCreateModuleProfile,
  useDeleteModuleProfile,
  useModuleProfile,
  useModuleProfiles,
  useUnassignModuleProfile,
  useUpdateModuleProfile,
} from "./useAccess.js";

function ModuleDialog({
  profile,
  knownModules,
  open,
  onOpenChange,
}: {
  profile: ModuleProfile | null;
  knownModules: string[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): JSX.Element {
  const createProfile = useCreateModuleProfile();
  const updateProfile = useUpdateModuleProfile();
  const [name, setName] = useState(profile?.name ?? "");
  const [description, setDescription] = useState(profile?.description ?? "");
  const [blocked, setBlocked] = useState(profile?.blocked_modules.join(", ") ?? "");
  const [error, setError] = useState<string | null>(null);
  const pending = createProfile.isPending || updateProfile.isPending;

  function parseModules(value: string): string[] {
    return [
      ...new Set(
        value
          .split(",")
          .map((item) => item.trim())
          .filter((item) => item !== ""),
      ),
    ];
  }

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    const blockedModules = parseModules(blocked);
    try {
      if (profile === null) {
        await createProfile.mutateAsync({
          name: name.trim(),
          description: description.trim() === "" ? null : description.trim(),
          blocked_modules: blockedModules,
        });
      } else {
        await updateProfile.mutateAsync({
          id: profile.id,
          name: name.trim(),
          description: description.trim() === "" ? null : description.trim(),
          blocked_modules: blockedModules,
        });
      }
      onOpenChange(false);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Saving failed.");
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        aria-label={profile === null ? "Create module profile" : "Edit module profile"}
      >
        <DialogHeader>
          <DialogTitle>
            {profile === null ? "Create module profile" : `Edit ${profile.name}`}
          </DialogTitle>
          <DialogDescription>
            Blocked modules vanish from navigation and answer 403 on every API call, whatever the
            member&apos;s roles allow.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="module-profile-name">Name</Label>
            <Input
              id="module-profile-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Counter staff"
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="module-profile-description">Description</Label>
            <Input
              id="module-profile-description"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="What this bundle blocks"
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="module-profile-blocked">Blocked modules (comma-separated)</Label>
            <Input
              id="module-profile-blocked"
              value={blocked}
              onChange={(event) => setBlocked(event.target.value)}
              placeholder="accounting, payroll"
              aria-describedby="blocked-modules-hint"
            />
            <p id="blocked-modules-hint" className="text-xs text-muted-foreground">
              Lowercase letters, digits and underscores.{" "}
              {knownModules.length > 0 && `Enabled now: ${knownModules.join(", ")}.`}
            </p>
          </div>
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

function ModuleProfileDetail({ profileId }: { profileId: string }): JSX.Element {
  const detailQuery = useModuleProfile(profileId);
  const assign = useAssignModuleProfile(profileId);
  const unassign = useUnassignModuleProfile(profileId);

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
          id={`assign-module-${profileId}`}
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
 * Module Profile editor (issue #92, slice 2): blocked-module bundles per
 * member. A block hides navigation, entities, reports and the API (403),
 * even when a role would allow them.
 */
export function ModuleProfilesPage(): JSX.Element {
  const profilesQuery = useModuleProfiles();
  const catalogQuery = useModuleCatalog();
  const deleteProfile = useDeleteModuleProfile();
  const [dialog, setDialog] = useState<{ profile: ModuleProfile | null; open: boolean }>({
    profile: null,
    open: false,
  });
  const [confirmDelete, setConfirmDelete] = useState<ModuleProfile | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  // Enabled modules from the catalog, for the block hint.
  const knownModules = (catalogQuery.data ?? []).filter((m) => m.enabled).map((m) => m.name);

  if (profilesQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading module profiles…
      </p>
    );
  }
  if (profilesQuery.isError) {
    const forbidden = profilesQuery.error instanceof ApiError && profilesQuery.error.isForbidden();
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden ? "Module profiles need an admin role." : "Could not load module profiles."}{" "}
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
          <CardTitle>Module profiles</CardTitle>
          <CardDescription>
            {profilesQuery.data.length} profiles. Blocking a module hides it in the UI and returns
            403 from the API.
          </CardDescription>
        </div>
        <Button
          size="sm"
          onClick={() => setDialog({ profile: null, open: true })}
          aria-label="Create module profile"
        >
          <Plus className="size-4" aria-hidden="true" />
          New profile
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {profilesQuery.data.length === 0 && (
          <p className="text-sm text-muted-foreground">
            No profiles yet — bundle the modules one team must never see.
          </p>
        )}
        {profilesQuery.data.map((profile) => (
          <section
            key={profile.id}
            aria-label={`Module profile ${profile.name}`}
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
            <div
              className="flex flex-wrap gap-1.5"
              aria-label={`Blocked modules in ${profile.name}`}
            >
              <EyeOff className="size-4 text-muted-foreground" aria-hidden="true" />
              {profile.blocked_modules.length === 0 && (
                <span className="text-sm text-muted-foreground">Blocks nothing yet.</span>
              )}
              {profile.blocked_modules.map((module) => (
                <Badge key={module} variant="secondary">
                  {module}
                </Badge>
              ))}
            </div>
            {expanded === profile.id && <ModuleProfileDetail profileId={profile.id} />}
          </section>
        ))}
      </CardContent>
      <ModuleDialog
        key={dialog.profile?.id ?? "new"}
        profile={dialog.profile}
        knownModules={knownModules}
        open={dialog.open}
        onOpenChange={(open) => setDialog({ profile: open ? dialog.profile : null, open })}
      />
      <ConfirmDialog
        open={confirmDelete !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmDelete(null);
        }}
        title={`Delete ${confirmDelete?.name ?? "profile"}?`}
        description="Members keep their roles; blocked modules return on their next request."
        confirmLabel="Delete profile"
        onConfirm={() => {
          if (confirmDelete !== null) deleteProfile.mutate(confirmDelete.id);
        }}
      />
    </Card>
  );
}
