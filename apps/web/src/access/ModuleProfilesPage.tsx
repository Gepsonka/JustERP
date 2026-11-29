import { ApiError, formatList, useI18n, type ModuleProfile } from "@justerp/engine";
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
import { useState, type SyntheticEvent, type JSX } from "react";
import { useModuleCatalog } from "../catalog/useModules.js";
import {
  useAssignModuleProfile,
  useCreateModuleProfile,
  useDeleteModuleProfile,
  useModuleProfile,
  useModuleProfiles,
  useUnassignModuleProfile,
  useUpdateModuleProfile,
} from "./useAccess.js";
import { UserPicker } from "./UserPicker.js";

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
  const { t, language } = useI18n();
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

  async function onSubmit(event: SyntheticEvent): Promise<void> {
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
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("access.module_profiles.save_failed"),
      );
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        aria-label={
          profile === null
            ? t("access.module_profiles.dialog_create_label")
            : t("access.module_profiles.dialog_edit_label")
        }
      >
        <DialogHeader>
          <DialogTitle>
            {profile === null
              ? t("access.module_profiles.dialog_create_title")
              : t("access.module_profiles.dialog_edit_title", { name: profile.name })}
          </DialogTitle>
          <DialogDescription>{t("access.module_profiles.dialog_hint")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="module-profile-name">{t("access.module_profiles.field_name")}</Label>
            <Input
              id="module-profile-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder={t("access.module_profiles.field_name_placeholder")}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="module-profile-description">
              {t("access.module_profiles.field_description")}
            </Label>
            <Input
              id="module-profile-description"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder={t("access.module_profiles.field_description_placeholder")}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="module-profile-blocked">
              {t("access.module_profiles.field_blocked")}
            </Label>
            <Input
              id="module-profile-blocked"
              value={blocked}
              onChange={(event) => setBlocked(event.target.value)}
              placeholder={t("access.module_profiles.field_blocked_placeholder")}
              aria-describedby="blocked-modules-hint"
            />
            <p id="blocked-modules-hint" className="text-xs text-muted-foreground">
              {t("access.module_profiles.blocked_hint")}{" "}
              {knownModules.length > 0 &&
                t("access.module_profiles.enabled_now", {
                  modules: formatList(knownModules, language),
                })}
            </p>
          </div>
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
                  ? t("access.module_profiles.create_profile")
                  : t("access.module_profiles.save_profile")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ModuleProfileDetail({ profileId }: { profileId: string }): JSX.Element {
  const { t } = useI18n();
  const detailQuery = useModuleProfile(profileId);
  const assign = useAssignModuleProfile(profileId);
  const unassign = useUnassignModuleProfile(profileId);

  if (detailQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("access.module_profiles.detail_loading")}
      </p>
    );
  }
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  if (detailQuery.isError || detailQuery.data === undefined) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("access.module_profiles.detail_load_failed")}{" "}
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
      <h3 className="text-sm font-medium">
        {t("access.module_profiles.assigned_members", { count: profile.member_count })}
      </h3>
      {(profile.members ?? []).length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("access.module_profiles.empty_members")}</p>
      ) : (
        <ul className="flex flex-col gap-1" aria-label={t("access.module_profiles.members_label")}>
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
                aria-label={t("access.module_profiles.unassign_label", { label: member.label })}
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
          {t("access.module_profiles.assign_heading")}
        </p>
        <UserPicker
          id={`assign-module-${profileId}`}
          label={t("access.module_profiles.assign_label")}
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
  const { t } = useI18n();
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
        {t("access.module_profiles.loading")}
      </p>
    );
  }
  if (profilesQuery.isError) {
    const forbidden = profilesQuery.error instanceof ApiError && profilesQuery.error.isForbidden();
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden
          ? t("access.module_profiles.load_forbidden")
          : t("access.module_profiles.load_failed")}{" "}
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
          <CardTitle>{t("access.module_profiles.title")}</CardTitle>
          <CardDescription>
            {t("access.module_profiles.description", { count: profilesQuery.data.length })}
          </CardDescription>
        </div>
        <Button
          size="sm"
          onClick={() => setDialog({ profile: null, open: true })}
          aria-label={t("access.module_profiles.create_label")}
        >
          <Plus className="size-4" aria-hidden="true" />
          {t("access.module_profiles.new_profile")}
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {profilesQuery.data.length === 0 && (
          <p className="text-sm text-muted-foreground">{t("access.module_profiles.empty")}</p>
        )}
        {profilesQuery.data.map((profile) => (
          <section
            key={profile.id}
            aria-label={t("access.module_profiles.section_label", { name: profile.name })}
            className="flex flex-col gap-2 rounded-lg border p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="min-w-0 flex-1 text-sm font-semibold">{profile.name}</h2>
              <Badge
                variant="outline"
                aria-label={t("access.module_profiles.count_label", {
                  count: profile.member_count,
                })}
              >
                {t("access.module_profiles.count_badge", { count: profile.member_count })}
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
            <div
              className="flex flex-wrap gap-1.5"
              aria-label={t("access.module_profiles.blocked_label", { name: profile.name })}
            >
              <EyeOff className="size-4 text-muted-foreground" aria-hidden="true" />
              {profile.blocked_modules.length === 0 && (
                <span className="text-sm text-muted-foreground">
                  {t("access.module_profiles.empty_blocked")}
                </span>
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
        title={t("access.module_profiles.delete_title", {
          name: confirmDelete?.name ?? t("access.module_profiles.fallback_name"),
        })}
        description={t("access.module_profiles.delete_description")}
        confirmLabel={t("access.module_profiles.delete_confirm")}
        onConfirm={() => {
          if (confirmDelete !== null) deleteProfile.mutate(confirmDelete.id);
        }}
      />
    </Card>
  );
}
