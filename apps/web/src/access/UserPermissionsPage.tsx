import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { ApiError, type TenantMember, type UserPermission } from "@justerp/engine";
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
import { Plus, Trash2, Users } from "lucide-react";
import { getApi } from "../app/api.js";
import { useNavigation } from "../engine/navigation.js";
import { UserPicker } from "./UserPicker.js";
import {
  useBulkUserPermissions,
  useCreateUserPermission,
  useDeleteUserPermission,
  useTenantMembers,
  useUserPermissions,
} from "./useAccess.js";

/** Entities the restriction may target (readable `/app/{entity}` entries). */
function useLinkableEntities(): string[] {
  const navigation = useNavigation();
  const entities = (navigation.data?.entries ?? [])
    .map((entry) => /^\/app\/([^/]+)$/.exec(entry.path)?.[1])
    .filter((entity): entity is string => entity !== undefined);
  return [...new Set(entities)].sort();
}

/** Record-value picker over the link search endpoint (permission-filtered). */
function ValuePicker({
  id,
  entity,
  value,
  onPick,
}: {
  id: string;
  entity: string;
  value: string | null;
  onPick: (id: string, label: string) => void;
}): JSX.Element {
  const [query, setQuery] = useState("");
  const [label, setLabel] = useState<string | null>(value);
  const [options, setOptions] = useState<{ id: string; name: string }[]>([]);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSearch(text: string): Promise<void> {
    setQuery(text);
    if (text.trim() === "" || entity === "") {
      setOptions([]);
      return;
    }
    setSearching(true);
    setError(null);
    try {
      const result = await getApi().searchLinks(entity, text, { limit: 8 });
      setOptions(
        result.items.map((item) => ({
          id: String(item.id),
          name: String(item.name ?? item.id),
        })),
      );
    } catch {
      setError("Search failed — type the record id instead.");
      setOptions([]);
    } finally {
      setSearching(false);
    }
  }

  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>Record</Label>
      <Input
        id={id}
        value={query}
        disabled={entity === ""}
        onChange={(event) => void onSearch(event.target.value)}
        placeholder={entity === "" ? "Pick an entity first" : "Search records…"}
        autoComplete="off"
      />
      <div aria-live="polite">
        {searching && (
          <p role="status" className="text-xs text-muted-foreground">
            Searching…
          </p>
        )}
        {error !== null && (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        )}
      </div>
      {options.length > 0 && (
        <ul aria-label="Record options" className="flex max-h-48 flex-col gap-1 overflow-y-auto">
          {options.map((option) => (
            <li key={option.id}>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="w-full justify-start"
                onClick={() => {
                  onPick(option.id, option.name);
                  setLabel(option.name);
                  setQuery("");
                  setOptions([]);
                }}
                aria-label={`Pick record ${option.name}`}
              >
                <span className="min-w-0 flex-1 truncate text-left">{option.name}</span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      {label !== null && value !== null && (
        <p className="text-xs text-muted-foreground">
          Selected: {label} <span className="font-mono">({value.slice(0, 8)}…)</span>
        </p>
      )}
    </div>
  );
}

function RestrictionDialog({
  members,
  entities,
  open,
  onOpenChange,
}: {
  members: TenantMember[];
  entities: string[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): JSX.Element {
  const createPermission = useCreateUserPermission();
  const bulkPermissions = useBulkUserPermissions();
  const [mode, setMode] = useState<"single" | "bulk">("single");
  const [userId, setUserId] = useState("");
  const [bulkIds, setBulkIds] = useState<string[]>([]);
  const [entity, setEntity] = useState(entities[0] ?? "");
  const [value, setValue] = useState<string | null>(null);
  const [applyToAll, setApplyToAll] = useState(true);
  const [scope, setScope] = useState("");
  const [isDefault, setIsDefault] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pending = createPermission.isPending || bulkPermissions.isPending;

  function toggleBulk(id: string): void {
    setBulkIds((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  }

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    const scoped = applyToAll
      ? []
      : [
          ...new Set(
            scope
              .split(",")
              .map((item) => item.trim())
              .filter((item) => item !== ""),
          ),
        ];
    const payload = {
      entity_key: entity,
      value: value ?? "",
      apply_to_all: applyToAll,
      entities: scoped,
      is_default: isDefault,
    };
    try {
      if (mode === "single") {
        if (userId === "") throw new Error("Pick the member this restriction applies to.");
        await createPermission.mutateAsync({ user_id: userId, ...payload });
      } else {
        if (bulkIds.length === 0) throw new Error("Tick at least one member.");
        await bulkPermissions.mutateAsync({ user_ids: bulkIds, ...payload });
      }
      onOpenChange(false);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Saving failed.");
    }
  }

  const canSave =
    entity !== "" &&
    value !== null &&
    (mode === "single" ? userId !== "" : bulkIds.length > 0) &&
    (applyToAll || scope.trim() !== "");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label="Add User Permission">
        <DialogHeader>
          <DialogTitle>Add User Permission</DialogTitle>
          <DialogDescription>
            Restrict members to one record of a linked type — it applies to every entity linking to
            it, in lists, link search, reports and exports.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div className="flex gap-2" role="group" aria-label="Assignment mode">
            <Button
              type="button"
              variant={mode === "single" ? "default" : "outline"}
              size="sm"
              onClick={() => setMode("single")}
              aria-pressed={mode === "single"}
            >
              One member
            </Button>
            <Button
              type="button"
              variant={mode === "bulk" ? "default" : "outline"}
              size="sm"
              onClick={() => setMode("bulk")}
              aria-pressed={mode === "bulk"}
            >
              <Users className="size-4" aria-hidden="true" />
              Bulk
            </Button>
          </div>
          {mode === "single" ? (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="up-user">Member</Label>
              <select
                id="up-user"
                className="h-11 rounded-md border border-input bg-background px-3 text-sm"
                value={userId}
                onChange={(event) => setUserId(event.target.value)}
              >
                <option value="">Pick a member…</option>
                {members.map((member) => (
                  <option key={member.id} value={member.id}>
                    {member.label}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <fieldset className="flex max-h-48 flex-col gap-1 overflow-y-auto">
              <legend className="text-sm font-medium">Members ({bulkIds.length} selected)</legend>
              {members.map((member) => (
                <label
                  key={member.id}
                  htmlFor={`up-bulk-${member.id}`}
                  className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
                >
                  <Checkbox
                    id={`up-bulk-${member.id}`}
                    checked={bulkIds.includes(member.id)}
                    onCheckedChange={() => toggleBulk(member.id)}
                  />
                  {member.label}
                </label>
              ))}
            </fieldset>
          )}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="up-entity">Linked entity</Label>
            <select
              id="up-entity"
              className="h-11 rounded-md border border-input bg-background px-3 text-sm"
              value={entity}
              onChange={(event) => {
                setEntity(event.target.value);
                setValue(null);
              }}
            >
              {entities.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </div>
          <ValuePicker id="up-value" entity={entity} value={value} onPick={(id) => setValue(id)} />
          <label
            htmlFor="up-apply-all"
            className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
          >
            <Checkbox
              id="up-apply-all"
              checked={applyToAll}
              onCheckedChange={(checked) => setApplyToAll(checked === true)}
            />
            Apply to every entity linking to {entity === "" ? "this type" : entity}
          </label>
          {!applyToAll && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="up-scope">Only these entities (comma-separated)</Label>
              <Input
                id="up-scope"
                value={scope}
                onChange={(event) => setScope(event.target.value)}
                placeholder="sales.SalesOrder, crm.Customer"
              />
            </div>
          )}
          <label
            htmlFor="up-default"
            className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
          >
            <Checkbox
              id="up-default"
              checked={isDefault}
              onCheckedChange={(checked) => setIsDefault(checked === true)}
            />
            Default — prefill this record in new documents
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
            <Button type="submit" disabled={pending || !canSave}>
              {pending ? "Saving…" : "Add restriction"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/**
 * User Permission manager (issue #92, slice 2): per-member restrictions
 * with a link-search value picker, bulk assignment, and confirm removal.
 * CSV import reuses the document import wizard, which cannot express
 * link-value rules — bulk assignment covers that need instead.
 */
export function UserPermissionsPage(): JSX.Element {
  const membersQuery = useTenantMembers("");
  const permissionsQuery = useUserPermissions(null);
  const deletePermission = useDeleteUserPermission();
  const entities = useLinkableEntities();
  const [dialogOpen, setDialogOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<UserPermission | null>(null);
  const [filterUser, setFilterUser] = useState("");

  if (membersQuery.isPending || permissionsQuery.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        Loading User Permissions…
      </p>
    );
  }
  if (membersQuery.isError || permissionsQuery.isError) {
    const forbidden =
      (membersQuery.error instanceof ApiError && membersQuery.error.isForbidden()) ||
      (permissionsQuery.error instanceof ApiError && permissionsQuery.error.isForbidden());
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden ? "User Permissions need an admin role." : "Could not load User Permissions."}{" "}
        <Button variant="outline" size="sm" onClick={() => void permissionsQuery.refetch()}>
          Retry
        </Button>
      </p>
    );
  }

  const members = membersQuery.data ?? [];
  const labelOf = new Map(members.map((member) => [member.id, member.label]));
  const rows = (permissionsQuery.data ?? []).filter(
    (row) => filterUser === "" || row.user_id === filterUser,
  );

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 space-y-0">
        <div>
          <CardTitle>User Permissions</CardTitle>
          <CardDescription>
            {permissionsQuery.data.length} restrictions. Each one narrows a member to specific
            records of a linked type, everywhere that type is linked.
          </CardDescription>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Label htmlFor="up-filter" className="sr-only">
            Filter by member
          </Label>
          <select
            id="up-filter"
            className="h-9 rounded-md border border-input bg-background px-3 text-sm"
            value={filterUser}
            onChange={(event) => setFilterUser(event.target.value)}
          >
            <option value="">Every member</option>
            {members.map((member) => (
              <option key={member.id} value={member.id}>
                {member.label}
              </option>
            ))}
          </select>
          <Button size="sm" onClick={() => setDialogOpen(true)} aria-label="Add User Permission">
            <Plus className="size-4" aria-hidden="true" />
            Add restriction
          </Button>
        </div>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        {rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No restrictions{filterUser === "" ? " yet" : " for this member"} — members see every
            record their roles allow.
          </p>
        ) : (
          <Table aria-label="User Permissions">
            <TableHeader>
              <TableRow>
                <TableHead>Member</TableHead>
                <TableHead>Restricted to</TableHead>
                <TableHead>Scope</TableHead>
                <TableHead>Default</TableHead>
                <TableHead>
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.id}>
                  <TableCell className="font-medium">
                    {labelOf.get(row.user_id) ?? "Someone"}
                  </TableCell>
                  <TableCell>
                    {row.entity_key}{" "}
                    <code className="font-mono text-xs text-muted-foreground">
                      {row.value.slice(0, 8)}…
                    </code>
                  </TableCell>
                  <TableCell>
                    {row.apply_to_all ? (
                      "Every entity"
                    ) : (
                      <span className="flex flex-wrap gap-1">
                        {row.entities.map((name) => (
                          <Badge key={name} variant="secondary">
                            {name}
                          </Badge>
                        ))}
                      </span>
                    )}
                  </TableCell>
                  <TableCell>{row.is_default ? "Yes" : "—"}</TableCell>
                  <TableCell>
                    <span className="flex justify-end">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        aria-label={`Remove restriction on ${row.entity_key}`}
                        onClick={() => setConfirmDelete(row)}
                      >
                        <Trash2 className="size-4" aria-hidden="true" />
                      </Button>
                    </span>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
      {dialogOpen && (
        <RestrictionDialog
          members={members}
          entities={entities}
          open={dialogOpen}
          onOpenChange={setDialogOpen}
        />
      )}
      <ConfirmDialog
        open={confirmDelete !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmDelete(null);
        }}
        title="Remove this restriction?"
        description="The member sees every record their roles allow again, on their next request."
        confirmLabel="Remove restriction"
        onConfirm={() => {
          if (confirmDelete !== null) deletePermission.mutate(confirmDelete.id);
        }}
      />
    </Card>
  );
}
