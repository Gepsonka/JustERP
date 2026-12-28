import {
  fieldLabel,
  useI18n,
  useIsTenantAdmin,
  type CustomField,
  type CustomFieldPatch,
} from "@justerp/engine";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@justerp/ui";
import { Pencil, Settings2, Trash2 } from "lucide-react";
import { useRef, useState, type JSX } from "react";
import {
  useCreateCustomField,
  useCustomFields,
  useCustomFieldValues,
  useDeleteCustomField,
  useUpdateCustomField,
} from "../engine/customFields.js";
import { useEntityMeta } from "../engine/metadata.js";
import { keepMovedFocus } from "../views/keepMovedFocus.js";
import { CustomFieldForm, type CustomFieldSubmit } from "./CustomFieldForm.js";
import { FieldManager } from "./FieldManager.js";
import { FormLayoutEditor } from "./FormLayoutEditor.js";
import { OrphanPanel } from "./OrphanPanel.js";
import { rowTypes } from "./rowTypes.js";
import { WorkflowNotice } from "./WorkflowNotice.js";

export interface CustomizeDialogProps {
  entity: string;
  entityLabel: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/**
 * Tenant Admin dialog to add and deactivate entity custom fields (#13).
 * "Add field" hosts the create/edit form; "Fields" lists the tenant's
 * custom fields with edit and deactivate actions. Writes invalidate the
 * entity's metadata queries, so the form, list columns, and filter bar
 * pick the field up at once. A document with tables offers their row types
 * too: a field of one is a column of its tables. Rows have no layout,
 * overrides or workflow of their own.
 */
export function CustomizeDialog({
  entity,
  entityLabel,
  open,
  onOpenChange,
}: CustomizeDialogProps): JSX.Element {
  const { t } = useI18n();
  const meta = useEntityMeta(entity);
  const rows = rowTypes(meta.data?.data.fields ?? []);
  /** Whose fields are shown: the entity, or one of its row types. */
  const [target, setTarget] = useState(entity);
  const ofRows = target !== entity;
  const fieldsQuery = useCustomFields(target);
  const [tab, setTab] = useState("add");
  const [editing, setEditing] = useState<CustomField | null>(null);
  const [deleting, setDeleting] = useState<CustomField | null>(null);
  const deleteButton = useRef<HTMLButtonElement | null>(null);
  const createField = useCreateCustomField(target, entity);
  const updateField = useUpdateCustomField(target, entity);
  const deleteField = useDeleteCustomField(target, entity);
  const stored = useCustomFieldValues(target, deleting?.name ?? null);
  const fields = fieldsQuery.data ?? [];

  function submit(values: CustomFieldSubmit, patch: CustomFieldPatch): Promise<unknown> {
    if (editing === null) {
      return createField.mutateAsync(values).then(() => setTab("fields"));
    }
    const name = editing.name;
    return updateField.mutateAsync({ name, patch }).then(() => {
      setEditing(null);
      setTab("fields");
    });
  }

  function startEdit(field: CustomField): void {
    setEditing(field);
    setTab("add");
  }

  function choose(next: string): void {
    setTarget(next);
    setEditing(null);
    if (tab !== "add" && tab !== "fields") setTab("add");
  }

  const pending = createField.isPending || updateField.isPending;

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        {/* Layout editor + preview need width and internal scroll: Radix
            locks body scroll, so without this the Save/Reset actions in a
            long field list would be unreachable (#41). */}
        <DialogContent
          aria-label={t("custom.dialog.label", { label: entityLabel })}
          className="max-h-[90vh] overflow-y-auto sm:max-w-3xl"
        >
          <DialogHeader>
            <DialogTitle>{t("custom.dialog.title", { label: entityLabel })}</DialogTitle>
            <DialogDescription>
              {t(ofRows ? "custom.dialog.hint_rows" : "custom.dialog.hint")}
            </DialogDescription>
          </DialogHeader>
          {rows.writable.length > 0 && (
            <div className="grid gap-1.5">
              <Label htmlFor="custom-target">{t("custom.dialog.target")}</Label>
              <Select value={target} onValueChange={choose}>
                <SelectTrigger id="custom-target" aria-describedby="custom-target-hint">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={entity}>{entityLabel}</SelectItem>
                  {rows.writable.map((row) => (
                    <SelectItem key={row.entity} value={row.entity}>
                      {t("custom.dialog.target_rows", { document: entityLabel, label: row.label })}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p id="custom-target-hint" className="text-xs text-muted-foreground">
                {t("custom.dialog.target_hint")}
              </p>
            </div>
          )}
          {rows.locked.length > 0 && (
            <p className="text-xs text-muted-foreground">
              {t("custom.dialog.target_locked", { label: rows.locked.join(", ") })}
            </p>
          )}
          <Tabs value={tab} onValueChange={setTab} className="min-w-0">
            <TabsList>
              <TabsTrigger value="add">
                {editing === null ? t("custom.fields.add") : t("custom.fields.edit")}
              </TabsTrigger>
              <TabsTrigger value="fields">
                {t("custom.dialog.fields_tab", { count: fields.length })}
              </TabsTrigger>
              {!ofRows && (
                <>
                  <TabsTrigger value="layout">{t("custom.dialog.layout_tab")}</TabsTrigger>
                  <TabsTrigger value="overrides">{t("custom.dialog.overrides_tab")}</TabsTrigger>
                </>
              )}
            </TabsList>
            <TabsContent value="add">
              <CustomFieldForm
                key={`${target}:${editing?.name ?? "new"}`}
                entity={target}
                ofRows={ofRows}
                editing={editing}
                pending={pending}
                onSubmit={submit}
              />
              {editing !== null && (
                <Button
                  type="button"
                  variant="ghost"
                  className="mt-2"
                  onClick={() => setEditing(null)}
                >
                  {t("custom.dialog.cancel_editing")}
                </Button>
              )}
            </TabsContent>
            <TabsContent value="fields">
              {fieldsQuery.isPending && <p role="status">{t("custom.dialog.loading")}</p>}
              {fieldsQuery.isError && (
                <p role="alert" className="text-sm text-destructive">
                  {t("custom.dialog.load_failed")}
                </p>
              )}
              {fieldsQuery.isSuccess && fields.length === 0 && (
                <p className="text-sm text-muted-foreground">{t("custom.dialog.empty")}</p>
              )}
              {fields.length > 0 && (
                <ul className="grid gap-2">
                  {fields.map((field) => (
                    <li
                      key={field.name}
                      className="flex flex-wrap items-center gap-2 rounded-md border border-border p-2"
                    >
                      <div className="min-w-0 flex-1 basis-40">
                        <p className="truncate text-sm font-medium">
                          {fieldLabel({ name: field.name, label: field.label })}
                        </p>
                        <p className="truncate font-mono text-xs text-muted-foreground">
                          {field.name} · {field.type}
                          {field.required ? t("custom.dialog.required_suffix") : ""}
                        </p>
                      </div>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        aria-label={t("custom.dialog.edit_field", { name: field.name })}
                        onClick={() => startEdit(field)}
                      >
                        <Pencil className="size-4" aria-hidden="true" />
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        aria-label={t("custom.dialog.deactivate_field", { name: field.name })}
                        disabled={deleteField.isPending}
                        onClick={(event) => {
                          deleteButton.current = event.currentTarget;
                          setDeleting(field);
                        }}
                      >
                        <Trash2 className="size-4" aria-hidden="true" />
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </TabsContent>
            <TabsContent value="layout">
              <FormLayoutEditor entity={entity} />
            </TabsContent>
            <TabsContent value="overrides">
              <div className="flex flex-col gap-6">
                <WorkflowNotice entity={entity} />
                <section aria-label={t("custom.dialog.overrides_label")}>
                  <h3 className="mb-2 text-sm font-semibold">
                    {t("custom.dialog.overrides_title")}
                  </h3>
                  <FieldManager entity={entity} />
                </section>
                <section aria-label={t("custom.orphans.title")}>
                  <h3 className="mb-2 text-sm font-semibold">{t("custom.orphans.title")}</h3>
                  <OrphanPanel entity={entity} />
                </section>
              </div>
            </TabsContent>
          </Tabs>
        </DialogContent>
      </Dialog>
      <AlertDialog open={deleting !== null} onOpenChange={(next) => !next && setDeleting(null)}>
        <AlertDialogContent
          onCloseAutoFocus={(event) => {
            if (!keepMovedFocus(event) && deleteButton.current?.isConnected) {
              event.preventDefault();
              deleteButton.current.focus();
            }
          }}
        >
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t("custom.dialog.deactivate_title", { label: deleting?.label ?? "" })}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t(ofRows ? "custom.dialog.deactivate_hint_rows" : "custom.dialog.deactivate_hint")}
            </AlertDialogDescription>
            {stored.isSuccess && (
              <p className="text-sm font-medium">
                {t(
                  ofRows ? "custom.dialog.deactivate_count_rows" : "custom.dialog.deactivate_count",
                  { count: stored.data.records },
                )}
              </p>
            )}
            {stored.isLoading && (
              <p role="status" className="text-sm text-muted-foreground">
                {t(
                  ofRows
                    ? "custom.dialog.deactivate_counting_rows"
                    : "custom.dialog.deactivate_counting",
                )}
              </p>
            )}
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("access.common.cancel")}</AlertDialogCancel>
            <AlertDialogAction
              disabled={stored.isLoading}
              onClick={() => {
                if (deleting !== null) {
                  deleteField.mutate(deleting.name, { onSuccess: () => setDeleting(null) });
                }
              }}
            >
              {t("custom.dialog.deactivate")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

export interface CustomizeButtonProps {
  entity: string;
  entityLabel: string;
}

/**
 * "Customize" entry for list and form pages (#13). Rendered only for
 * Tenant Admins; everyone else never sees it.
 */
export function CustomizeButton({ entity, entityLabel }: CustomizeButtonProps): JSX.Element | null {
  const { t } = useI18n();
  const isAdmin = useIsTenantAdmin();
  const [open, setOpen] = useState(false);
  if (!isAdmin) return null;
  return (
    <>
      <Button type="button" variant="outline" onClick={() => setOpen(true)}>
        <Settings2 className="size-4" aria-hidden="true" />
        {t("custom.dialog.customize")}
      </Button>
      {open && (
        <CustomizeDialog
          entity={entity}
          entityLabel={entityLabel}
          open={open}
          onOpenChange={setOpen}
        />
      )}
    </>
  );
}
