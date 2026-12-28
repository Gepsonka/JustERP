import { ApiError, formatNumber, useI18n, type AccessRole } from "@justerp/engine";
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
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@justerp/ui";
import { Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useState, type SyntheticEvent, type JSX } from "react";
import { useAccessRoles, useCreateRole, useDeleteRole, useUpdateRole } from "./useAccess.js";

/** One row's edit dialog (create and rename share it). */
function RoleDialog({
  role,
  open,
  onOpenChange,
}: {
  role: AccessRole | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): JSX.Element {
  const { t, roleLabel } = useI18n();
  const createRole = useCreateRole();
  const updateRole = useUpdateRole();
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [deskAccess, setDeskAccess] = useState(role?.desk_access ?? true);
  const [error, setError] = useState<string | null>(null);
  const pending = createRole.isPending || updateRole.isPending;

  async function onSubmit(event: SyntheticEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    try {
      if (role === null) {
        await createRole.mutateAsync({
          name: name.trim(),
          description: description.trim() === "" ? null : description.trim(),
          desk_access: deskAccess,
        });
      } else {
        await updateRole.mutateAsync({
          id: role.id,
          name: name.trim(),
          description: description.trim() === "" ? null : description.trim(),
          desk_access: deskAccess,
        });
      }
      onOpenChange(false);
    } catch (caught) {
      const message = caught instanceof Error ? caught.message : "";
      setError(
        message.includes("last Administrator")
          ? t("access.roles.last_admin_error")
          : message !== ""
            ? message
            : t("access.roles.save_failed"),
      );
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        aria-label={
          role === null
            ? t("access.roles.dialog_create_label")
            : t("access.roles.dialog_edit_label", { name: roleLabel(role.name) })
        }
      >
        <DialogHeader>
          <DialogTitle>
            {role === null
              ? t("access.roles.dialog_create_title")
              : t("access.roles.dialog_edit_title", { name: roleLabel(role.name) })}
          </DialogTitle>
          <DialogDescription>
            {role?.standard === true
              ? t("access.roles.dialog_standard_hint")
              : t("access.roles.dialog_custom_hint")}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="role-name">{t("access.roles.field_name")}</Label>
            <Input
              id="role-name"
              value={name}
              disabled={role?.standard === true}
              onChange={(event) => setName(event.target.value)}
              placeholder={t("access.roles.field_name_placeholder")}
            />
            {role?.standard === true && (
              <p className="text-xs text-muted-foreground">{t("access.roles.standard_note")}</p>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="role-description">{t("access.roles.field_description")}</Label>
            <Input
              id="role-description"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder={t("access.roles.field_description_placeholder")}
            />
          </div>
          <label
            htmlFor="role-desk"
            className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
          >
            <Checkbox
              id="role-desk"
              checked={deskAccess}
              onCheckedChange={(checked) => setDeskAccess(checked === true)}
            />
            {t("access.roles.desk_label")}
          </label>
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
                : role === null
                  ? t("access.roles.create_role")
                  : t("access.roles.save_role")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/**
 * Role editor (issue #92, slice 2): list every tenant role with member
 * counts, create custom roles with the desk-access flag, and surface the
 * standard-role and last-Administrator guardrails as messages.
 */
export function RolesPage(): JSX.Element {
  const { t, language, roleLabel } = useI18n();
  const rolesQuery = useAccessRoles();
  const deleteRole = useDeleteRole();
  const [dialog, setDialog] = useState<{ role: AccessRole | null; open: boolean }>({
    role: null,
    open: false,
  });
  const [confirmDelete, setConfirmDelete] = useState<AccessRole | null>(null);

  if (rolesQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("access.roles.loading")}
      </p>
    );
  }
  if (rolesQuery.isError) {
    const forbidden = rolesQuery.error instanceof ApiError && rolesQuery.error.isForbidden();
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden ? t("access.roles.load_forbidden") : t("access.roles.load_failed")}{" "}
        <Button variant="outline" size="sm" onClick={() => void rolesQuery.refetch()}>
          {t("access.common.retry")}
        </Button>
      </p>
    );
  }

  // Guardrail failures (standard role, last Administrator) surface as an
  // error toast from the mutation — the dialog stays a pure confirm step.
  function onDelete(role: AccessRole): void {
    deleteRole.mutate(role.id);
  }

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 space-y-0">
        <div>
          <CardTitle>{t("access.roles.title")}</CardTitle>
          <CardDescription>
            {t("access.roles.description", { count: rolesQuery.data.length })}
          </CardDescription>
        </div>
        <Button
          size="sm"
          onClick={() => setDialog({ role: null, open: true })}
          aria-label={t("access.roles.create_label")}
        >
          <Plus className="size-4" aria-hidden="true" />
          {t("access.roles.new_role")}
        </Button>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <Table aria-label={t("access.roles.table_label")}>
          <TableHeader>
            <TableRow>
              <TableHead>{t("access.roles.col_name")}</TableHead>
              <TableHead>{t("access.roles.col_members")}</TableHead>
              <TableHead>{t("access.roles.col_desk")}</TableHead>
              <TableHead>
                <span className="sr-only">{t("access.roles.col_actions")}</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rolesQuery.data.map((role) => (
              <TableRow key={role.id}>
                <TableCell>
                  <span className="flex flex-wrap items-center gap-2 font-medium">
                    {roleLabel(role.name)}
                    {roleLabel(role.name) !== role.name && (
                      // The name that workflows and imports go by.
                      <span className="text-xs text-muted-foreground">{role.name}</span>
                    )}
                    {role.standard && (
                      <Badge
                        variant="secondary"
                        aria-label={t("access.roles.standard_label", {
                          name: roleLabel(role.name),
                        })}
                      >
                        <ShieldCheck className="size-3" aria-hidden="true" />
                        {t("access.roles.standard_badge")}
                      </Badge>
                    )}
                  </span>
                  {role.description && (
                    <span className="block text-xs text-muted-foreground">{role.description}</span>
                  )}
                </TableCell>
                <TableCell>{formatNumber(role.member_count, language)}</TableCell>
                <TableCell>
                  {role.desk_access ? t("access.common.yes") : t("access.common.no")}
                </TableCell>
                <TableCell>
                  <span className="flex justify-end gap-1">
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={t("access.roles.edit_label", { name: roleLabel(role.name) })}
                      onClick={() => setDialog({ role, open: true })}
                    >
                      <Pencil className="size-4" aria-hidden="true" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={t("access.roles.delete_label", { name: roleLabel(role.name) })}
                      disabled={role.standard}
                      title={role.standard ? t("access.roles.delete_disabled") : undefined}
                      onClick={() => setConfirmDelete(role)}
                    >
                      <Trash2 className="size-4" aria-hidden="true" />
                    </Button>
                  </span>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
      <RoleDialog
        key={dialog.role?.id ?? "new"}
        role={dialog.role}
        open={dialog.open}
        onOpenChange={(open) => setDialog({ role: open ? dialog.role : null, open })}
      />
      <ConfirmDialog
        open={confirmDelete !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmDelete(null);
        }}
        title={t("access.roles.delete_title", {
          name:
            confirmDelete === null
              ? t("access.roles.fallback_name")
              : roleLabel(confirmDelete.name),
        })}
        description={t("access.roles.delete_description")}
        confirmLabel={t("access.roles.delete_confirm")}
        onConfirm={() => {
          if (confirmDelete !== null) onDelete(confirmDelete);
        }}
      />
    </Card>
  );
}
