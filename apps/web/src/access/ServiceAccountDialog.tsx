import {
  useI18n,
  type ServiceAccount,
  type ServiceAccountRecordType,
  type ServiceAccountScope,
} from "@justerp/engine";
import {
  Button,
  Checkbox,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
  cn,
} from "@justerp/ui";
import { Plus, Trash2 } from "lucide-react";
import { useMemo, useRef, useState, type JSX, type SyntheticEvent } from "react";
import { ErrorAlert } from "./ErrorAlert.js";
import {
  isUnfinished,
  LimitsEditor,
  NO_DRAFT,
  RecordTypeOptions,
  SELECT_CLASS,
  toggled,
} from "./ServiceAccountLimits.js";
import { useSaveServiceAccount } from "./useServiceAccounts.js";

/** What the server stores at most. */
const MAX_DESCRIPTION_LENGTH = 500;

/** Amending makes a new document, so it comes and goes with creating. */
function toggleAction(actions: string[], action: string): string[] {
  const next = toggled(actions, action);
  if (action === "amend" && next.includes("amend")) return [...new Set([...next, "create"])];
  if (action === "create" && !next.includes("create")) {
    return next.filter((item) => item !== "amend");
  }
  return next;
}

function ScopeEditor({
  scope,
  recordType,
  onChange,
  onRemove,
}: {
  scope: ServiceAccountScope;
  /** What the caller may give; undefined when they hold nothing on the type. */
  recordType: ServiceAccountRecordType | undefined;
  onChange: (scope: ServiceAccountScope) => void;
  onRemove: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const label = recordType?.label ?? scope.entity;
  const actions = [...new Set([...(recordType?.actions ?? []), ...scope.actions])];
  const levels = [...new Set([...(recordType?.field_levels ?? []), ...scope.field_levels])].sort(
    (a, b) => a - b,
  );
  return (
    <fieldset className="flex min-w-0 flex-col gap-1 rounded-md border p-3">
      <legend className="px-1 text-sm font-medium">{label}</legend>
      <div className="flex flex-wrap items-center gap-x-4">
        {actions.map((action) => (
          <label
            key={action}
            htmlFor={`scope-${scope.entity}-${action}`}
            className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
          >
            <Checkbox
              id={`scope-${scope.entity}-${action}`}
              // Every scope reads: the answer to a change shows the document.
              checked={action === "read" || scope.actions.includes(action)}
              disabled={action === "read"}
              onCheckedChange={() =>
                onChange({ ...scope, actions: toggleAction(scope.actions, action) })
              }
            />
            {t(`access.service_accounts.action_${action}`)}
          </label>
        ))}
        {levels.map((level) => (
          <label
            key={level}
            htmlFor={`scope-${scope.entity}-level-${level}`}
            className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
          >
            <Checkbox
              id={`scope-${scope.entity}-level-${level}`}
              checked={scope.field_levels.includes(level)}
              onCheckedChange={() =>
                onChange({ ...scope, field_levels: toggled(scope.field_levels, level) })
              }
            />
            {t("access.service_accounts.field_level", { level })}
          </label>
        ))}
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="ms-auto"
          aria-label={t("access.service_accounts.remove_scope", { name: label })}
          onClick={onRemove}
        >
          <Trash2 className="size-4" aria-hidden="true" />
        </Button>
      </div>
    </fieldset>
  );
}

/** Create or edit a service account: its name, scopes and limits. */
export function ServiceAccountDialog({
  account,
  recordTypes: unsortedTypes,
  onClose,
  onCloseAutoFocus,
}: {
  account: ServiceAccount | null;
  recordTypes: ServiceAccountRecordType[];
  onClose: (saved: ServiceAccount | null) => void;
  onCloseAutoFocus: (event: Event) => void;
}): JSX.Element {
  const { t, language } = useI18n();
  const save = useSaveServiceAccount();
  const [name, setName] = useState(account?.name ?? "");
  const [description, setDescription] = useState(account?.description ?? "");
  const [scopes, setScopes] = useState(account?.scopes ?? []);
  const [limits, setLimits] = useState(account?.limits ?? []);
  const [limitDraft, setLimitDraft] = useState(NO_DRAFT);
  const [adding, setAdding] = useState("");
  /** Saving was refused; the next choice takes the message away. */
  const [refused, setRefused] = useState(false);
  const addSelect = useRef<HTMLSelectElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const recordTypes = useMemo(
    () =>
      [...unsortedTypes].sort(
        (a, b) =>
          a.module_label.localeCompare(b.module_label, language) ||
          a.label.localeCompare(b.label, language),
      ),
    [unsortedTypes, language],
  );
  const typeOf = new Map(recordTypes.map((type) => [type.entity, type]));
  const unused = recordTypes.filter(
    (type) => !scopes.some((scope) => scope.entity === type.entity),
  );

  function addScope(): void {
    setScopes([...scopes, { entity: adding, actions: ["read"], field_levels: [] }]);
    setAdding("");
    // The button is disabled now and can't keep the focus.
    addSelect.current?.focus();
  }

  function onSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    // What was chosen and not added would be lost, and with it a limit.
    if (adding !== "" || isUnfinished(limitDraft, limits)) {
      setRefused(true);
      const field = adding !== "" ? "#scope-add" : "#limit-value";
      form.current?.querySelector<HTMLElement>(field)?.focus();
      return;
    }
    // Saving scopes makes the caller answer for them, so send only what changed:
    // correcting a name is no taking over (the page has an action for that).
    const changed = {
      ...(JSON.stringify(scopes) === JSON.stringify(account?.scopes ?? []) ? {} : { scopes }),
      ...(JSON.stringify(limits) === JSON.stringify(account?.limits ?? []) ? {} : { limits }),
    };
    save.mutate(
      { account, input: { name: name.trim(), description: description.trim(), ...changed } },
      { onSuccess: onClose },
    );
  }

  const notAdded =
    refused && adding !== ""
      ? t("access.service_accounts.scope_not_added", {
          type: typeOf.get(adding)?.label ?? adding,
          add: t("access.service_accounts.add"),
          none: t("access.service_accounts.pick_record_type"),
        })
      : undefined;

  return (
    <Dialog open onOpenChange={(open) => !open && onClose(null)}>
      <DialogContent
        className="max-h-[90dvh] max-w-2xl overflow-y-auto"
        onCloseAutoFocus={onCloseAutoFocus}
      >
        <DialogHeader>
          <DialogTitle>
            {account === null
              ? t("access.service_accounts.create_title")
              : t("access.service_accounts.edit_title", { name: account.name })}
          </DialogTitle>
          <DialogDescription>{t("access.service_accounts.dialog_hint")}</DialogDescription>
        </DialogHeader>
        <form ref={form} onSubmit={onSubmit} className="flex min-w-0 flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="service-account-name">{t("access.service_accounts.name")}</Label>
            <Input
              id="service-account-name"
              value={name}
              maxLength={100}
              autoComplete="off"
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="service-account-description">
              {t("access.service_accounts.description_label")}
            </Label>
            <Input
              id="service-account-description"
              value={description}
              maxLength={MAX_DESCRIPTION_LENGTH}
              onChange={(event) => setDescription(event.target.value)}
            />
          </div>
          <section aria-label={t("access.service_accounts.scopes")} className="flex flex-col gap-3">
            <h3 className="text-sm font-medium">{t("access.service_accounts.scopes")}</h3>
            <p className="text-xs text-muted-foreground">
              {t("access.service_accounts.scopes_hint")}
            </p>
            {scopes.map((scope) => (
              <ScopeEditor
                key={scope.entity}
                scope={scope}
                recordType={typeOf.get(scope.entity)}
                onChange={(next) =>
                  setScopes(scopes.map((item) => (item.entity === next.entity ? next : item)))
                }
                onRemove={() => setScopes(scopes.filter((item) => item.entity !== scope.entity))}
              />
            ))}
            <Label htmlFor="scope-add">{t("access.service_accounts.add_scope")}</Label>
            {/* The arrow keys change a select, so a choice alone must not give a right yet. */}
            <div className="flex flex-wrap gap-2">
              <select
                id="scope-add"
                ref={addSelect}
                aria-invalid={notAdded !== undefined}
                aria-describedby={notAdded === undefined ? undefined : "scope-add-problem"}
                className={cn(SELECT_CLASS, "min-w-0 grow basis-56")}
                value={adding}
                onChange={(event) => {
                  setAdding(event.target.value);
                  setRefused(false);
                }}
              >
                <option value="">{t("access.service_accounts.pick_record_type")}</option>
                <RecordTypeOptions types={unused} />
              </select>
              <Button
                type="button"
                variant="outline"
                className="h-11"
                disabled={adding === ""}
                onClick={addScope}
              >
                <Plus className="size-4" aria-hidden="true" />
                {t("access.service_accounts.add")}
              </Button>
            </div>
            {notAdded !== undefined && (
              <p id="scope-add-problem" role="alert" className="text-xs text-destructive">
                {notAdded}
              </p>
            )}
          </section>
          <LimitsEditor
            limits={limits}
            scopes={scopes}
            recordTypes={recordTypes}
            onChange={setLimits}
            draft={limitDraft}
            onDraft={(draft) => {
              setLimitDraft(draft);
              setRefused(false);
            }}
            refused={refused}
          />
          <ErrorAlert error={save.error} />
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onClose(null)}>
              {t("access.common.cancel")}
            </Button>
            <Button type="submit" disabled={save.isPending || name.trim() === ""}>
              {save.isPending ? t("access.common.saving") : t("access.service_accounts.save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
