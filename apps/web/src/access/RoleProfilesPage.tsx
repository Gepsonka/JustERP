import { ApiError, useI18n, type AccessRole, type RoleProfile } from "@justerp/engine";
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
import { useState, type SyntheticEvent, type JSX } from "react";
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
import { UserPicker } from "./UserPicker.js";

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
  const { t, roleLabel } = useI18n();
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

  async function onSubmit(event: SyntheticEvent): Promise<void> {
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
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("access.role_profiles.save_failed"),
      );
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        aria-label={
          profile === null
            ? t("access.role_profiles.dialog_create_label")
            : t("access.role_profiles.dialog_edit_label")
        }
      >
        <DialogHeader>
          <DialogTitle>
            {profile === null
              ? t("access.role_profiles.dialog_create_title")
              : t("access.role_profiles.dialog_edit_title", { name: profile.name })}
          </DialogTitle>
          <DialogDescription>{t("access.role_profiles.dialog_hint")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="profile-name">{t("access.role_profiles.field_name")}</Label>
            <Input
              id="profile-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder={t("access.role_profiles.field_name_placeholder")}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="profile-description">
              {t("access.role_profiles.field_description")}
            </Label>
            <Input
              id="profile-description"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder={t("access.role_profiles.field_description_placeholder")}
            />
          </div>
          <fieldset className="flex flex-col gap-1">
            <legend className="text-sm font-medium">
              {t("access.role_profiles.roles_legend")}
            </legend>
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
                {roleLabel(role.name)}
                {role.standard && (
                  <Badge variant="secondary" className="ms-1">
                    {t("access.roles.standard_badge")}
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
              {t("access.common.cancel")}
            </Button>
            <Button type="submit" disabled={pending || name.trim() === ""}>
              {pending
                ? t("access.common.saving")
                : profile === null
                  ? t("access.role_profiles.create_profile")
                  : t("access.role_profiles.save_profile")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ProfileDetail({ profileId }: { profileId: string }): JSX.Element {
  const { t, roleLabel } = useI18n();
  const detailQuery = useRoleProfile(profileId);
  const assign = useAssignRoleProfile(profileId);
  const unassign = useUnassignRoleProfile(profileId);

  if (detailQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("access.role_profiles.detail_loading")}
      </p>
    );
  }
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  if (detailQuery.isError || detailQuery.data === undefined) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("access.role_profiles.detail_load_failed")}{" "}
        <Button variant="outline" size="sm" onClick={() => void detailQuery.refetch()}>
          {t("access.common.retry")}
        </Button>
      </p>
    );
  }
  const profile = detailQuery.data;
  const memberIds = (profile.members ?? []).map((member) => member.id);
  return (
    <div className="flex flex-col gap-3">
      <div
        className="flex flex-wrap gap-1.5"
        aria-label={t("access.role_profiles.roles_label", { name: profile.name })}
      >
        {profile.roles.length === 0 && (
          <span className="text-sm text-muted-foreground">
            {t("access.role_profiles.empty_roles")}
          </span>
        )}
        {profile.roles.map((role) => (
          <Badge key={role} variant="secondary">
            {roleLabel(role)}
          </Badge>
        ))}
      </div>
      <h3 className="text-sm font-medium">
        {t("access.role_profiles.assigned_members", { count: profile.member_count })}
      </h3>
      {(profile.members ?? []).length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("access.role_profiles.empty_members")}</p>
      ) : (
        <ul className="flex flex-col gap-1" aria-label={t("access.role_profiles.members_label")}>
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
                aria-label={t("access.role_profiles.unassign_label", { label: member.label })}
                disabled={unassign.isPending}
                onClick={() => unassign.mutate(member.id)}
              >
                <UserMinus className="size-4" aria-hidden="true" />
                {t("access.common.unassign")}
              </Button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-col gap-1.5 rounded-md border p-3">
        <p className="flex items-center gap-1.5 text-sm font-medium">
          <UserPlus className="size-4" aria-hidden="true" />
          {t("access.role_profiles.assign_heading")}
        </p>
        <UserPicker
          id={`assign-${profileId}`}
          label={t("access.role_profiles.assign_label")}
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
  const { t } = useI18n();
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
        {t("access.role_profiles.loading")}
      </p>
    );
  }
  if (profilesQuery.isError || rolesQuery.isError) {
    const forbidden =
      (profilesQuery.error instanceof ApiError && profilesQuery.error.isForbidden()) ||
      (rolesQuery.error instanceof ApiError && rolesQuery.error.isForbidden());
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden
          ? t("access.role_profiles.load_forbidden")
          : t("access.role_profiles.load_failed")}{" "}
        <Button variant="outline" size="sm" onClick={() => void profilesQuery.refetch()}>
          {t("access.common.retry")}
        </Button>
      </p>
    );
  }

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 space-y-0">
        <div>
          <CardTitle>{t("access.role_profiles.title")}</CardTitle>
          <CardDescription>
            {t("access.role_profiles.description", { count: profilesQuery.data.length })}
          </CardDescription>
        </div>
        <Button
          size="sm"
          onClick={() => setDialog({ profile: null, open: true })}
          aria-label={t("access.role_profiles.create_label")}
        >
          <Plus className="size-4" aria-hidden="true" />
          {t("access.role_profiles.new_profile")}
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {profilesQuery.data.length === 0 && (
          <p className="text-sm text-muted-foreground">{t("access.role_profiles.empty")}</p>
        )}
        {profilesQuery.data.map((profile) => (
          <section
            key={profile.id}
            aria-label={t("access.role_profiles.section_label", { name: profile.name })}
            className="flex flex-col gap-2 rounded-lg border p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="min-w-0 flex-1 text-sm font-semibold">{profile.name}</h2>
              <Badge
                variant="outline"
                aria-label={t("access.role_profiles.count_label", { count: profile.member_count })}
              >
                {t("access.role_profiles.count_badge", { count: profile.member_count })}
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
                {expanded === profile.id ? t("access.common.hide") : t("access.common.manage")}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={t("access.roles.edit_label", { name: profile.name })}
                onClick={() => setDialog({ profile, open: true })}
              >
                <Pencil className="size-4" aria-hidden="true" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={t("access.roles.delete_label", { name: profile.name })}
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
        title={t("access.role_profiles.delete_title", {
          name: confirmDelete?.name ?? t("access.role_profiles.fallback_name"),
        })}
        description={t("access.role_profiles.delete_description")}
        confirmLabel={t("access.role_profiles.delete_confirm")}
        onConfirm={() => {
          if (confirmDelete !== null) deleteProfile.mutate(confirmDelete.id);
        }}
      />
    </Card>
  );
}
