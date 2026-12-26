import {
  useI18n,
  type Document,
  type FieldDef,
  type ServiceAccount,
  type ServiceAccountLimit,
  type ServiceAccountRecordType,
  type ServiceAccountScope,
} from "@justerp/engine";
import {
  Badge,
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
} from "@justerp/ui";
import { Trash2, X } from "lucide-react";
import { useMemo, useState, type JSX, type SyntheticEvent } from "react";
import { useTitledRecords } from "../views/useTitledRecords.js";
import { ErrorAlert } from "./ErrorAlert.js";
import { RecordPicker } from "./RecordPicker.js";
import { useSaveServiceAccount } from "./useServiceAccounts.js";

const SELECT_CLASS = "h-11 rounded-md border border-input bg-background px-3 text-sm";

/** `values` with `value` added or taken away. */
function toggled<Value>(values: Value[], value: Value): Value[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value];
}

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
    <fieldset className="flex flex-col gap-1 rounded-md border p-3">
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

/** The titles of the picked records, by id; the text says so where there is none to show. */
function useLimitTitles(limits: ServiceAccountLimit[]): Map<string, string> {
  // A limit reads like a link to its record, so the loading of a list serves here too.
  const [fields, links] = useMemo<[FieldDef[], Document[]]>(
    () => [
      limits.map(({ entity }) => ({ name: entity, type: "link", target: entity })),
      limits.flatMap(({ entity, values }) => values.map((id) => ({ id, [entity]: id }))),
    ],
    [limits],
  );
  const titled = useTitledRecords(fields, links);
  return new Map(
    limits
      .flatMap(({ entity, values }) => values.map(() => entity))
      .map((entity, index) => [String(links[index]?.id), String(titled[index]?.[entity])]),
  );
}

function LimitsEditor({
  limits,
  recordTypes,
  onChange,
}: {
  limits: ServiceAccountLimit[];
  recordTypes: ServiceAccountRecordType[];
  onChange: (limits: ServiceAccountLimit[]) => void;
}): JSX.Element {
  const { t } = useI18n();
  const [entity, setEntity] = useState("");
  const titles = useLimitTitles(limits);
  const labelOf = new Map(recordTypes.map((type) => [type.entity, type.label]));

  function setValues(target: string, values: string[]): void {
    const others = limits.filter((limit) => limit.entity !== target);
    onChange(values.length === 0 ? others : [...others, { entity: target, values }]);
  }
  function valuesOf(target: string): string[] {
    return limits.find((limit) => limit.entity === target)?.values ?? [];
  }

  return (
    <fieldset className="flex flex-col gap-3">
      <legend className="text-sm font-medium">{t("access.service_accounts.limits")}</legend>
      <p className="text-xs text-muted-foreground">{t("access.service_accounts.limits_hint")}</p>
      {limits.map((limit) => (
        <div key={limit.entity} className="flex flex-wrap items-center gap-1.5 text-sm">
          <span>{labelOf.get(limit.entity) ?? limit.entity}:</span>
          {limit.values.map((value) => {
            const title = titles.get(value) ?? "";
            return (
              <Badge key={value} variant="secondary" className="gap-1">
                {title}
                <button
                  type="button"
                  className="relative after:absolute after:-inset-2"
                  aria-label={t("access.service_accounts.remove_limit", { name: title })}
                  onClick={() => setValues(limit.entity, toggled(limit.values, value))}
                >
                  <X className="size-3" aria-hidden="true" />
                </button>
              </Badge>
            );
          })}
        </div>
      ))}
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="limit-entity">{t("access.service_accounts.limit_entity")}</Label>
        <select
          id="limit-entity"
          className={SELECT_CLASS}
          value={entity}
          onChange={(event) => setEntity(event.target.value)}
        >
          <option value="">{t("access.service_accounts.limit_none")}</option>
          {recordTypes.map((type) => (
            <option key={type.entity} value={type.entity}>
              {type.label}
            </option>
          ))}
        </select>
      </div>
      {entity !== "" && (
        <RecordPicker
          key={entity}
          id="limit-value"
          entity={entity}
          value={null}
          onPick={(id) => setValues(entity, [...new Set([...valuesOf(entity), id])])}
        />
      )}
    </fieldset>
  );
}

/** Create or edit a service account: its name, scopes and limits. */
export function ServiceAccountDialog({
  account,
  recordTypes,
  onClose,
}: {
  account: ServiceAccount | null;
  recordTypes: ServiceAccountRecordType[];
  onClose: (saved: ServiceAccount | null) => void;
}): JSX.Element {
  const { t } = useI18n();
  const save = useSaveServiceAccount();
  const [name, setName] = useState(account?.name ?? "");
  const [description, setDescription] = useState(account?.description ?? "");
  const [scopes, setScopes] = useState(account?.scopes ?? []);
  const [limits, setLimits] = useState(account?.limits ?? []);
  const typeOf = new Map(recordTypes.map((type) => [type.entity, type]));
  const unused = recordTypes.filter(
    (type) => !scopes.some((scope) => scope.entity === type.entity),
  );

  function onSubmit(event: SyntheticEvent): void {
    event.preventDefault();
    // Saving scopes makes the caller answer for them, so send only what changed.
    const changed = {
      ...(JSON.stringify(scopes) === JSON.stringify(account?.scopes ?? []) ? {} : { scopes }),
      ...(JSON.stringify(limits) === JSON.stringify(account?.limits ?? []) ? {} : { limits }),
    };
    save.mutate(
      { account, input: { name: name.trim(), description: description.trim(), ...changed } },
      { onSuccess: onClose },
    );
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose(null)}>
      <DialogContent className="max-h-[90dvh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>
            {account === null
              ? t("access.service_accounts.create_title")
              : t("access.service_accounts.edit_title", { name: account.name })}
          </DialogTitle>
          <DialogDescription>{t("access.service_accounts.dialog_hint")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={onSubmit} className="flex flex-col gap-4">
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
            <select
              id="scope-add"
              className={SELECT_CLASS}
              value=""
              onChange={(event) =>
                setScopes([
                  ...scopes,
                  { entity: event.target.value, actions: ["read"], field_levels: [] },
                ])
              }
            >
              <option value="">{t("access.service_accounts.pick_record_type")}</option>
              {unused.map((type) => (
                <option key={type.entity} value={type.entity}>
                  {type.label}
                </option>
              ))}
            </select>
          </section>
          <LimitsEditor limits={limits} recordTypes={recordTypes} onChange={setLimits} />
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
