import { ApiError, useI18n, type TenantMember, type UserPermission } from "@justerp/engine";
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
import { useState, type SyntheticEvent, type JSX } from "react";
import { getApi } from "../app/api.js";
import { useNavigation } from "../engine/navigation.js";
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
  const { t } = useI18n();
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
          id: item.id,
          name: item.name ?? item.id,
        })),
      );
    } catch {
      setError(t("access.user_permissions.search_failed"));
      setOptions([]);
    } finally {
      setSearching(false);
    }
  }

  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{t("access.user_permissions.record_label")}</Label>
      <Input
        id={id}
        value={query}
        disabled={entity === ""}
        onChange={(event) => void onSearch(event.target.value)}
        placeholder={
          entity === ""
            ? t("access.user_permissions.pick_entity_first")
            : t("access.user_permissions.search_records")
        }
        autoComplete="off"
      />
      <div aria-live="polite">
        {searching && (
          <p role="status" className="text-xs text-muted-foreground">
            {t("access.user_permissions.searching")}
          </p>
        )}
        {error !== null && (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        )}
      </div>
      {options.length > 0 && (
        <ul
          aria-label={t("access.user_permissions.record_options")}
          className="flex max-h-48 flex-col gap-1 overflow-y-auto"
        >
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
                aria-label={t("access.user_permissions.pick_record", { name: option.name })}
              >
                <span className="min-w-0 flex-1 truncate text-start">{option.name}</span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      {label !== null && value !== null && (
        <p className="text-xs text-muted-foreground">
          {t("access.user_permissions.selected_record", { label })}{" "}
          <span className="font-mono">({value.slice(0, 8)}…)</span>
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
  const { t } = useI18n();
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

  async function onSubmit(event: SyntheticEvent): Promise<void> {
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
        if (userId === "") throw new Error(t("access.user_permissions.pick_member_error"));
        await createPermission.mutateAsync({ user_id: userId, ...payload });
      } else {
        if (bulkIds.length === 0) throw new Error(t("access.user_permissions.tick_member_error"));
        await bulkPermissions.mutateAsync({ user_ids: bulkIds, ...payload });
      }
      onOpenChange(false);
    } catch (caught) {
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("access.user_permissions.save_failed"),
      );
    }
  }

  const canSave =
    entity !== "" &&
    value !== null &&
    (mode === "single" ? userId !== "" : bulkIds.length > 0) &&
    (applyToAll || scope.trim() !== "");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label={t("access.user_permissions.dialog_label")}>
        <DialogHeader>
          <DialogTitle>{t("access.user_permissions.dialog_title")}</DialogTitle>
          <DialogDescription>{t("access.user_permissions.dialog_hint")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4">
          <div
            className="flex gap-2"
            role="group"
            aria-label={t("access.user_permissions.assignment_label")}
          >
            <Button
              type="button"
              variant={mode === "single" ? "default" : "outline"}
              size="sm"
              onClick={() => setMode("single")}
              aria-pressed={mode === "single"}
            >
              {t("access.user_permissions.mode_single")}
            </Button>
            <Button
              type="button"
              variant={mode === "bulk" ? "default" : "outline"}
              size="sm"
              onClick={() => setMode("bulk")}
              aria-pressed={mode === "bulk"}
            >
              <Users className="size-4" aria-hidden="true" />
              {t("access.user_permissions.mode_bulk")}
            </Button>
          </div>
          {mode === "single" ? (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="up-user">{t("access.user_permissions.member_label")}</Label>
              <select
                id="up-user"
                className="h-11 rounded-md border border-input bg-background px-3 text-sm"
                value={userId}
                onChange={(event) => setUserId(event.target.value)}
              >
                <option value="">{t("access.user_permissions.pick_member")}</option>
                {members.map((member) => (
                  <option key={member.id} value={member.id}>
                    {member.label}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <fieldset className="flex max-h-48 flex-col gap-1 overflow-y-auto">
              <legend className="text-sm font-medium">
                {t("access.user_permissions.bulk_legend", { count: bulkIds.length })}
              </legend>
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
            <Label htmlFor="up-entity">{t("access.user_permissions.entity_label")}</Label>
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
            {t("access.user_permissions.apply_all", {
              entity: entity === "" ? t("access.user_permissions.this_type") : entity,
            })}
          </label>
          {!applyToAll && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="up-scope">{t("access.user_permissions.scope_label")}</Label>
              <Input
                id="up-scope"
                value={scope}
                onChange={(event) => setScope(event.target.value)}
                placeholder={t("access.user_permissions.scope_placeholder")}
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
            {t("access.user_permissions.default_label")}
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
              {pending ? t("access.common.saving") : t("access.user_permissions.add_restriction")}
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
  const { t } = useI18n();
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
        {t("access.user_permissions.loading")}
      </p>
    );
  }
  if (membersQuery.isError || permissionsQuery.isError) {
    const forbidden =
      (membersQuery.error instanceof ApiError && membersQuery.error.isForbidden()) ||
      (permissionsQuery.error instanceof ApiError && permissionsQuery.error.isForbidden());
    return (
      <p role="alert" className="text-sm text-destructive">
        {forbidden
          ? t("access.user_permissions.load_forbidden")
          : t("access.user_permissions.load_failed")}{" "}
        <Button variant="outline" size="sm" onClick={() => void permissionsQuery.refetch()}>
          {t("access.common.retry")}
        </Button>
      </p>
    );
  }

  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  const members = membersQuery.data ?? [];
  const labelOf = new Map(members.map((member) => [member.id, member.label]));
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
  const rows = (permissionsQuery.data ?? []).filter(
    (row) => filterUser === "" || row.user_id === filterUser,
  );

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 space-y-0">
        <div>
          <CardTitle>{t("access.user_permissions.title")}</CardTitle>
          <CardDescription>
            {t("access.user_permissions.description", {
              // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
              count: (permissionsQuery.data ?? []).length,
            })}
          </CardDescription>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Label htmlFor="up-filter" className="sr-only">
            {t("access.user_permissions.filter_label")}
          </Label>
          <select
            id="up-filter"
            className="h-9 rounded-md border border-input bg-background px-3 text-sm"
            value={filterUser}
            onChange={(event) => setFilterUser(event.target.value)}
          >
            <option value="">{t("access.user_permissions.every_member")}</option>
            {members.map((member) => (
              <option key={member.id} value={member.id}>
                {member.label}
              </option>
            ))}
          </select>
          <Button
            size="sm"
            onClick={() => setDialogOpen(true)}
            aria-label={t("access.user_permissions.dialog_label")}
          >
            <Plus className="size-4" aria-hidden="true" />
            {t("access.user_permissions.add_button")}
          </Button>
        </div>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        {rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {t("access.user_permissions.empty", { filtered: filterUser !== "" })}
          </p>
        ) : (
          <Table aria-label={t("access.user_permissions.title")}>
            <TableHeader>
              <TableRow>
                <TableHead>{t("access.user_permissions.col_member")}</TableHead>
                <TableHead>{t("access.user_permissions.col_restricted")}</TableHead>
                <TableHead>{t("access.user_permissions.col_scope")}</TableHead>
                <TableHead>{t("access.user_permissions.col_default")}</TableHead>
                <TableHead>
                  <span className="sr-only">{t("access.roles.col_actions")}</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.id}>
                  <TableCell className="font-medium">
                    {labelOf.get(row.user_id) ?? t("access.inspector.someone")}
                  </TableCell>
                  <TableCell>
                    {row.entity_key}{" "}
                    <code className="font-mono text-xs text-muted-foreground">
                      {row.value.slice(0, 8)}…
                    </code>
                  </TableCell>
                  <TableCell>
                    {row.apply_to_all ? (
                      t("access.user_permissions.every_entity")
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
                  <TableCell>
                    {row.is_default
                      ? t("access.common.yes")
                      : t("access.user_permissions.not_default")}
                  </TableCell>
                  <TableCell>
                    <span className="flex justify-end">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        aria-label={t("access.user_permissions.remove_label", {
                          entity: row.entity_key,
                        })}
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
        title={t("access.user_permissions.remove_title")}
        description={t("access.user_permissions.remove_description")}
        confirmLabel={t("access.user_permissions.remove_confirm")}
        onConfirm={() => {
          if (confirmDelete !== null) deletePermission.mutate(confirmDelete.id);
        }}
      />
    </Card>
  );
}
