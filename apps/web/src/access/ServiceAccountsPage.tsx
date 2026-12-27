import { useI18n, type ServiceAccount, type ServiceAccountScope } from "@justerp/engine";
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
import { Bot, Pencil, Plus, Trash2 } from "lucide-react";
import { useRef, useState, type JSX, type RefObject } from "react";
import { ErrorAlert } from "./ErrorAlert.js";
import { isHeldBack, NotInEffect, useActionNames } from "./NotInEffect.js";
import { ServiceAccountDialog } from "./ServiceAccountDialog.js";
import { LimitsSummary } from "./ServiceAccountLimits.js";
import { ServiceAccountSecrets } from "./ServiceAccountSecrets.js";
import { useReturnFocus } from "./useReturnFocus.js";
import {
  useDeleteServiceAccount,
  useEnableServiceAccount,
  useServiceAccountRecordTypes,
  useServiceAccounts,
  useTakeOverServiceAccount,
} from "./useServiceAccounts.js";

/** Who answers for an account, and how somebody else does when that no longer works. */
function Answers({
  account,
  labelOf,
  onTakenOver,
  nextFocus,
}: {
  account: ServiceAccount;
  labelOf: (entity: string) => string;
  onTakenOver: () => void;
  /** Gets the focus when the account is taken over, as the button is gone then. */
  nextFocus: RefObject<HTMLElement | null>;
}): JSX.Element | null {
  const { t } = useI18n();
  const takeOver = useTakeOverServiceAccount();
  const [asking, setAsking] = useState(false);
  const focus = useReturnFocus(nextFocus);
  const name = account.granted_by_name ?? t("access.service_accounts.unnamed");

  if (!isHeldBack(account)) {
    if (account.granted_by === null) return null;
    return (
      <p className="text-xs text-muted-foreground">
        {t("access.service_accounts.answers", {
          name: account.granted_by_left ? t("access.service_accounts.person_left", { name }) : name,
        })}
      </p>
    );
  }
  let reason = t("access.service_accounts.not_in_effect", { name });
  if (account.granted_by_left) reason = t("access.service_accounts.answers_left", { name });
  if (account.granted_by === null) reason = t("access.service_accounts.answers_deleted");
  return (
    <>
      <NotInEffect
        reason={reason}
        missing={account.granted_by_left ? undefined : account.not_in_effect}
        labelOf={labelOf}
      >
        <Button
          type="button"
          variant="outline"
          size="sm"
          aria-label={t("access.service_accounts.take_over_label", { name: account.name })}
          // Not `disabled`: the button has the focus while the account is taken over.
          aria-disabled={takeOver.isPending}
          onClick={(event) => {
            if (takeOver.isPending) return;
            focus.openedBy(event.currentTarget);
            setAsking(true);
          }}
        >
          {t("access.service_accounts.take_over")}
        </Button>
        <ErrorAlert error={takeOver.error} />
      </NotInEffect>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={t("access.service_accounts.take_over_title", { name: account.name })}
        description={[
          t("access.service_accounts.take_over_description"),
          ...(account.secrets.some(isHeldBack)
            ? [t("access.service_accounts.take_over_secrets")]
            : []),
        ].join(" ")}
        confirmLabel={t("access.service_accounts.take_over")}
        cancelLabel={t("access.common.cancel")}
        onConfirm={() =>
          takeOver.mutate(account, {
            onSuccess: () => {
              onTakenOver();
              focus.afterwards();
            },
          })
        }
        onCloseAutoFocus={focus.onCloseAutoFocus}
      />
    </>
  );
}

function AccountCard({
  account,
  labelOf,
  open,
  onToggle,
  onTakenOver,
  onEdit,
  onDelete,
}: {
  account: ServiceAccount;
  labelOf: (entity: string) => string;
  open: boolean;
  onToggle: () => void;
  onTakenOver: () => void;
  onEdit: (button: HTMLElement) => void;
  onDelete: (button: HTMLElement) => void;
}): JSX.Element {
  const { t } = useI18n();
  const toggle = useRef<HTMLButtonElement>(null);
  const enable = useEnableServiceAccount();
  const named = useActionNames();
  const heldBackSecrets = account.secrets.filter(isHeldBack).length;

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
          <h2 className="min-w-0 break-words text-sm font-semibold">{account.name}</h2>
          {!account.enabled && (
            <Badge variant="secondary">{t("access.service_accounts.disabled")}</Badge>
          )}
        </div>
        <div className="flex items-center sm:gap-2">
          <Button
            ref={toggle}
            type="button"
            variant="ghost"
            size="sm"
            aria-expanded={open}
            onClick={onToggle}
          >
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
            onClick={(event) => onEdit(event.currentTarget)}
          >
            <Pencil className="size-4" aria-hidden="true" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={t("access.roles.delete_label", { name: account.name })}
            onClick={(event) => onDelete(event.currentTarget)}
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
      {account.limits.length > 0 && <LimitsSummary limits={account.limits} labelOf={labelOf} />}
      <Answers account={account} labelOf={labelOf} onTakenOver={onTakenOver} nextFocus={toggle} />
      {!open && heldBackSecrets > 0 && (
        <NotInEffect
          reason={t("access.service_accounts.secrets_not_in_effect", { count: heldBackSecrets })}
          labelOf={labelOf}
        />
      )}
      <ErrorAlert error={enable.error} />
      {open && <ServiceAccountSecrets account={account} labelOf={labelOf} nextFocus={toggle} />}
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
  const newButton = useRef<HTMLButtonElement>(null);
  const focus = useReturnFocus(newButton);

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
        <Button
          ref={newButton}
          size="sm"
          onClick={(event) => {
            focus.openedBy(event.currentTarget);
            setEditing("new");
          }}
        >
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
            // Its secrets may need a change next.
            onTakenOver={() => setExpanded(account.id)}
            onEdit={(button) => {
              focus.openedBy(button);
              setEditing(account);
            }}
            onDelete={(button) => {
              focus.openedBy(button);
              setDeleting(account);
            }}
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
          onCloseAutoFocus={focus.onCloseAutoFocus}
        />
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={t("access.service_accounts.delete_title", { name: deleting?.name ?? "" })}
        description={t("access.service_accounts.delete_description")}
        confirmLabel={t("access.service_accounts.delete_confirm")}
        cancelLabel={t("access.common.cancel")}
        onConfirm={() =>
          deleting !== null && remove.mutate(deleting.id, { onSuccess: focus.afterwards })
        }
        onCloseAutoFocus={focus.onCloseAutoFocus}
      />
    </Card>
  );
}
