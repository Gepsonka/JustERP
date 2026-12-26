import {
  formatList,
  useI18n,
  type ServiceAccount,
  type ServiceAccountScope,
} from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  ConfirmDialog,
} from "@justerp/ui";
import { Bot, Pencil, Plus, Trash2, TriangleAlert } from "lucide-react";
import { useState, type JSX } from "react";
import { ErrorAlert } from "./ErrorAlert.js";
import { ServiceAccountDialog } from "./ServiceAccountDialog.js";
import { ServiceAccountSecrets } from "./ServiceAccountSecrets.js";
import {
  useDeleteServiceAccount,
  useEnableServiceAccount,
  useServiceAccountRecordTypes,
  useServiceAccounts,
} from "./useServiceAccounts.js";

function AccountCard({
  account,
  labelOf,
  open,
  onToggle,
  onEdit,
  onDelete,
}: {
  account: ServiceAccount;
  labelOf: (entity: string) => string;
  open: boolean;
  onToggle: () => void;
  onEdit: () => void;
  onDelete: () => void;
}): JSX.Element {
  const { t, language } = useI18n();
  const enable = useEnableServiceAccount();
  const missing = Object.entries(account.not_in_effect);

  function named(actions: string[]): string {
    return formatList(
      actions.map((action) =>
        action.startsWith("level ")
          ? t("access.service_accounts.field_level", { level: action.slice("level ".length) })
          : t(`access.service_accounts.action_${action}`),
      ),
      language,
    );
  }
  function summary(scope: ServiceAccountScope): string {
    const levels = scope.field_levels.map((level) => `level ${level}`);
    return `${labelOf(scope.entity)}: ${named([...scope.actions, ...levels])}`;
  }

  return (
    <section aria-label={account.name} className="flex flex-col gap-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2">
        {/* On a phone the name has a line of its own. */}
        <div className="flex min-w-0 grow basis-full items-center gap-2 sm:basis-0">
          <Bot className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <h2 className="min-w-0 truncate text-sm font-semibold">{account.name}</h2>
          {!account.enabled && (
            <Badge variant="secondary">{t("access.service_accounts.disabled")}</Badge>
          )}
        </div>
        <div className="flex items-center sm:gap-2">
          <Button type="button" variant="ghost" size="sm" aria-expanded={open} onClick={onToggle}>
            {t("access.service_accounts.secrets", { count: account.secrets.length })}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={enable.isPending}
            onClick={() => enable.mutate({ account, enabled: !account.enabled })}
          >
            {account.enabled
              ? t("access.service_accounts.disable")
              : t("access.service_accounts.enable")}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={t("access.roles.edit_label", { name: account.name })}
            onClick={onEdit}
          >
            <Pencil className="size-4" aria-hidden="true" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={t("access.roles.delete_label", { name: account.name })}
            onClick={onDelete}
          >
            <Trash2 className="size-4" aria-hidden="true" />
          </Button>
        </div>
      </div>
      {account.description !== null && (
        <p className="text-xs text-muted-foreground">{account.description}</p>
      )}
      {account.scopes.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("access.service_accounts.no_scopes")}</p>
      ) : (
        <ul className="text-sm">
          {account.scopes.map((scope) => (
            <li key={scope.entity}>{summary(scope)}</li>
          ))}
        </ul>
      )}
      {account.limits.length > 0 && (
        <p className="text-sm text-muted-foreground">
          {t("access.service_accounts.limited_to", {
            types: formatList(
              account.limits.map((limit) => `${labelOf(limit.entity)} (${limit.values.length})`),
              language,
            ),
          })}
        </p>
      )}
      {missing.length > 0 && (
        <div className="flex gap-2 rounded-md border border-warning/50 p-2 text-sm">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden="true" />
          <div>
            <p>{t("access.service_accounts.not_in_effect")}</p>
            <ul>
              {missing.map(([entity, actions]) => (
                <li key={entity}>
                  {labelOf(entity)}: {named(actions)}
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
      <ErrorAlert error={enable.error} />
      {open && <ServiceAccountSecrets account={account} />}
    </section>
  );
}

/**
 * Service accounts for administrators (issue 412): identities for programs,
 * authorised by scopes on record types instead of roles.
 */
export function ServiceAccountsPage(): JSX.Element {
  const { t } = useI18n();
  const accounts = useServiceAccounts();
  const recordTypes = useServiceAccountRecordTypes();
  const remove = useDeleteServiceAccount();
  const [editing, setEditing] = useState<ServiceAccount | "new" | null>(null);
  const [deleting, setDeleting] = useState<ServiceAccount | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  if (accounts.isPending || recordTypes.isPending) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("access.service_accounts.loading")}
      </p>
    );
  }
  if (accounts.isError || recordTypes.isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("access.service_accounts.load_failed")}{" "}
        <Button
          variant="outline"
          size="sm"
          onClick={() => void Promise.all([accounts.refetch(), recordTypes.refetch()])}
        >
          {t("access.common.retry")}
        </Button>
      </p>
    );
  }
  const labels = new Map(recordTypes.data.map((type) => [type.entity, type.label]));

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 space-y-0">
        <div className="max-w-prose">
          <CardTitle>{t("access.service_accounts.title")}</CardTitle>
          <CardDescription>{t("access.service_accounts.description")}</CardDescription>
        </div>
        <Button size="sm" onClick={() => setEditing("new")}>
          <Plus className="size-4" aria-hidden="true" />
          {t("access.service_accounts.new")}
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {accounts.data.length === 0 && (
          <p className="text-sm text-muted-foreground">{t("access.service_accounts.empty")}</p>
        )}
        <ErrorAlert error={remove.error} />
        {accounts.data.map((account) => (
          <AccountCard
            key={account.id}
            account={account}
            labelOf={(entity) => labels.get(entity) ?? entity}
            open={expanded === account.id}
            onToggle={() => setExpanded(expanded === account.id ? null : account.id)}
            onEdit={() => setEditing(account)}
            onDelete={() => setDeleting(account)}
          />
        ))}
      </CardContent>
      {editing !== null && (
        <ServiceAccountDialog
          account={editing === "new" ? null : editing}
          recordTypes={recordTypes.data}
          onClose={(saved) => {
            setEditing(null);
            // A new account needs a secret next.
            if (editing === "new" && saved !== null) setExpanded(saved.id);
          }}
        />
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={t("access.service_accounts.delete_title", { name: deleting?.name ?? "" })}
        description={t("access.service_accounts.delete_description")}
        confirmLabel={t("access.service_accounts.delete_confirm")}
        cancelLabel={t("access.common.cancel")}
        onConfirm={() => deleting !== null && remove.mutate(deleting.id)}
      />
    </Card>
  );
}
