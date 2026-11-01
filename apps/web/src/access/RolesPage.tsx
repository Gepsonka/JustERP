import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { ApiError, type AccessRole } from "@justerp/engine";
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
import { useAccessRoles, useCreateRole, useDeleteRole, useUpdateRole } from "./useAccess.js";

function roleError(message: string): string {
  if (message.includes("last Administrator")) {
    return "This is the last Administrator grant, so it cannot go. Give another member the Administrator role first.";
  }
  return message;
}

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
  const createRole = useCreateRole();
  const updateRole = useUpdateRole();
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [deskAccess, setDeskAccess] = useState(role?.desk_access ?? true);
  const [error, setError] = useState<string | null>(null);
  const pending = createRole.isPending || updateRole.isPending;

  async function onSubmit(event: FormEvent): Promise<void> {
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
      setError(roleError(caught instanceof Error ? caught.message : "Saving failed."));
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label={role === null ? "Create role" : `Edit role ${role.name}`}>
        <DialogHeader>
          <DialogTitle>{role === null ? "Create role" : `Edit ${role.name}`}</DialogTitle>
          <DialogDescription>
            {role?.standard === true
              ? "Standard roles keep their names; desk access stays editable."
              : "Custom roles hold the rights the Permission matrix grants them."}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="role-name">Name</Label>
            <Input
              id="role-name"
              value={name}
              disabled={role?.standard === true}
              onChange={(event) => setName(event.target.value)}
              placeholder="Warehouse Staff"
            />
            {role?.standard === true && (
              <p className="text-xs text-muted-foreground">
                Standard roles cannot be renamed or deleted.
              </p>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="role-description">Description</Label>
            <Input
              id="role-description"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="What this role is for"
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
            Desk access (without it, the role never opens the desk UI)
          </label>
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
              {pending ? "Saving…" : role === null ? "Create role" : "Save role"}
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
        Loading roles…
      </p>
    );
  }
  if (rolesQuery.isError) {
    const forbidden = rolesQuery.error instanceof ApiError && rolesQuery.error.isForbidden();
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden ? "Role management needs an admin role." : "Could not load roles."}{" "}
        <Button variant="outline" size="sm" onClick={() => void rolesQuery.refetch()}>
          Retry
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
          <CardTitle>Roles</CardTitle>
          <CardDescription>
            {rolesQuery.data.length} roles. Standard roles are protected; the last Administrator
            grant cannot go.
          </CardDescription>
        </div>
        <Button
          size="sm"
          onClick={() => setDialog({ role: null, open: true })}
          aria-label="Create role"
        >
          <Plus className="size-4" aria-hidden="true" />
          New role
        </Button>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <Table aria-label="Tenant roles">
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>Members</TableHead>
              <TableHead>Desk</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rolesQuery.data.map((role) => (
              <TableRow key={role.id}>
                <TableCell>
                  <span className="flex flex-wrap items-center gap-2 font-medium">
                    {role.name}
                    {role.standard && (
                      <Badge variant="secondary" aria-label={`${role.name} is a standard role`}>
                        <ShieldCheck className="size-3" aria-hidden="true" />
                        Standard
                      </Badge>
                    )}
                  </span>
                  {role.description && (
                    <span className="block text-xs text-muted-foreground">{role.description}</span>
                  )}
                </TableCell>
                <TableCell>{role.member_count}</TableCell>
                <TableCell>{role.desk_access ? "Yes" : "No"}</TableCell>
                <TableCell>
                  <span className="flex justify-end gap-1">
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={`Edit ${role.name}`}
                      onClick={() => setDialog({ role, open: true })}
                    >
                      <Pencil className="size-4" aria-hidden="true" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={`Delete ${role.name}`}
                      disabled={role.standard}
                      title={role.standard ? "Standard roles cannot be deleted." : undefined}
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
        title={`Delete ${confirmDelete?.name ?? "role"}?`}
        description="Members lose every right that came only from this role. This cannot be undone."
        confirmLabel="Delete role"
        onConfirm={() => {
          if (confirmDelete !== null) onDelete(confirmDelete);
        }}
      />
    </Card>
  );
}
