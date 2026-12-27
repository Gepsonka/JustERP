import {
  formatDateTime,
  useI18n,
  type IssuedServiceAccountSecret,
  type ServiceAccount,
  type ServiceAccountSecret,
} from "@justerp/engine";
import {
  Button,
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
import { Copy, KeyRound } from "lucide-react";
import { useState, type JSX, type RefObject } from "react";
import { ErrorAlert } from "./ErrorAlert.js";
import { isHeldBack, NotInEffect } from "./NotInEffect.js";
import { useReturnFocus } from "./useReturnFocus.js";
import {
  useIssueServiceAccountSecret,
  useRevokeServiceAccountSecret,
} from "./useServiceAccounts.js";

/** An account has the new secret and the one it replaces, never more. */
const MAX_SECRETS = 2;
const OVERLAPS = [0, 24, 168] as const;

function CopyField({
  id,
  label,
  value,
}: {
  id: string;
  label: string;
  value: string;
}): JSX.Element {
  const { t } = useI18n();
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  async function copy(): Promise<void> {
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("failed");
    }
  }
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <div className="flex gap-2">
        <Input id={id} readOnly value={value} className="font-mono" autoComplete="off" />
        <Button
          type="button"
          variant="outline"
          aria-label={t("access.service_accounts.copy_label", { name: label })}
          onClick={() => void copy()}
        >
          <Copy className="size-4" aria-hidden="true" />
          {t("access.service_accounts.copy")}
        </Button>
      </div>
      <p role="status" className="text-xs text-muted-foreground">
        {state === "copied" && t("access.service_accounts.copied")}
        {state === "failed" && t("access.service_accounts.copy_failed")}
      </p>
    </div>
  );
}

/** The one time a secret is on screen: only its own button closes it. */
function IssuedSecretDialog({
  issued,
  onClose,
  onCloseAutoFocus,
}: {
  issued: IssuedServiceAccountSecret;
  onClose: () => void;
  onCloseAutoFocus: (event: Event) => void;
}): JSX.Element {
  const { t } = useI18n();
  return (
    // Escape and a click beside the dialog must not lose the secret.
    <Dialog open>
      <DialogContent closeButton={false} onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>{t("access.service_accounts.issued_title")}</DialogTitle>
          <DialogDescription>{t("access.service_accounts.issued_hint")}</DialogDescription>
        </DialogHeader>
        <CopyField
          id="issued-client-id"
          label={t("access.service_accounts.client_id")}
          value={issued.client_id}
        />
        <CopyField
          id="issued-client-secret"
          label={t("access.service_accounts.client_secret")}
          value={issued.client_secret}
        />
        <DialogFooter>
          <Button type="button" onClick={onClose}>
            {t("access.service_accounts.issued_done")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** The live secrets of one account: issue, change over, revoke. */
export function ServiceAccountSecrets({
  account,
  labelOf,
  nextFocus,
}: {
  account: ServiceAccount;
  labelOf: (entity: string) => string;
  /** Gets the focus when a button here is gone or can't be used any more. */
  nextFocus: RefObject<HTMLElement | null>;
}): JSX.Element {
  const { t, language } = useI18n();
  const issue = useIssueServiceAccountSecret(account.id);
  const revoke = useRevokeServiceAccountSecret(account.id);
  const [overlap, setOverlap] = useState<number>(24);
  const [revoking, setRevoking] = useState<ServiceAccountSecret | null>(null);
  const focus = useReturnFocus(nextFocus);
  const error = issue.error ?? revoke.error;
  const overlapId = `overlap-${account.id}`;

  const full = account.secrets.length >= MAX_SECRETS;

  function issuer(secret: ServiceAccountSecret): string {
    if (secret.created_by === null) return t("access.service_accounts.nobody");
    const name = secret.created_by_name ?? t("access.service_accounts.unnamed");
    return secret.created_by_left ? t("access.service_accounts.person_left", { name }) : name;
  }

  /** Why a program with this secret can't do what the scopes say. */
  function whyHeldBack(secret: ServiceAccountSecret): string {
    if (secret.created_by === null) return t("access.service_accounts.secret_deleted");
    const name = secret.created_by_name ?? t("access.service_accounts.unnamed");
    return secret.created_by_left
      ? t("access.service_accounts.secret_left", { name })
      : t("access.service_accounts.secret_not_in_effect", { name });
  }

  function whatToDo(secret: ServiceAccountSecret): string {
    const replaced = account.secrets.some((other) => other !== secret && !isHeldBack(other));
    if (replaced) return t("access.service_accounts.secret_replaced");
    return full
      ? t("access.service_accounts.secret_replace_full")
      : t("access.service_accounts.secret_replace");
  }

  function facts(secret: ServiceAccountSecret): string {
    const when = (value: string): string => formatDateTime(value, language);
    return [
      t("access.service_accounts.secret_created", {
        when: when(secret.created_at),
        who: issuer(secret),
      }),
      secret.last_used_at === null
        ? t("access.service_accounts.secret_unused")
        : t("access.service_accounts.secret_used", { when: when(secret.last_used_at) }),
      ...(secret.expires_at === null
        ? []
        : [t("access.service_accounts.secret_ends", { when: when(secret.expires_at) })]),
    ].join(" · ");
  }

  return (
    <div className="flex flex-col gap-3 border-t pt-3">
      {account.secrets.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("access.service_accounts.no_secrets")}</p>
      ) : (
        <ul
          aria-label={t("access.service_accounts.secrets_label", { name: account.name })}
          className="flex flex-col gap-2"
        >
          {account.secrets.map((secret) => (
            <li
              key={secret.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2"
            >
              <div className="min-w-0 flex-1">
                <p className="font-mono text-sm">…{secret.hint}</p>
                <p className="text-xs text-muted-foreground">{facts(secret)}</p>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                aria-label={t("access.service_accounts.revoke_label", { hint: secret.hint })}
                onClick={(event) => {
                  focus.openedBy(event.currentTarget);
                  setRevoking(secret);
                }}
              >
                {t("access.service_accounts.revoke")}
              </Button>
              {isHeldBack(secret) && (
                <div className="basis-full">
                  <NotInEffect
                    reason={whyHeldBack(secret)}
                    missing={secret.created_by_left ? undefined : secret.not_in_effect}
                    labelOf={labelOf}
                  >
                    <p>{whatToDo(secret)}</p>
                  </NotInEffect>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap items-end gap-3">
        {account.secrets.length > 0 && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={overlapId}>{t("access.service_accounts.overlap")}</Label>
            <select
              id={overlapId}
              className="h-9 rounded-md border border-input bg-background px-3 text-sm"
              value={overlap}
              onChange={(event) => setOverlap(Number(event.target.value))}
            >
              {OVERLAPS.map((hours) => (
                <option key={hours} value={hours}>
                  {t(`access.service_accounts.overlap_${hours}`)}
                </option>
              ))}
            </select>
          </div>
        )}
        <Button
          type="button"
          size="sm"
          disabled={full}
          // Not `disabled`: the button has the focus while the secret is made.
          aria-disabled={issue.isPending}
          onClick={(event) => {
            if (issue.isPending) return;
            focus.openedBy(event.currentTarget);
            issue.mutate(overlap);
          }}
        >
          <KeyRound className="size-4" aria-hidden="true" />
          {t("access.service_accounts.issue")}
        </Button>
      </div>
      {full && (
        <p className="text-xs text-muted-foreground">{t("access.service_accounts.two_secrets")}</p>
      )}
      <ErrorAlert error={error} />
      {/* `reset` drops the secret from memory when the dialog closes. */}
      {issue.data !== undefined && (
        <IssuedSecretDialog
          issued={issue.data}
          onClose={() => issue.reset()}
          onCloseAutoFocus={focus.onCloseAutoFocus}
        />
      )}
      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => !open && setRevoking(null)}
        title={t("access.service_accounts.revoke_title", { hint: revoking?.hint ?? "" })}
        description={t("access.service_accounts.revoke_description")}
        confirmLabel={t("access.service_accounts.revoke")}
        cancelLabel={t("access.common.cancel")}
        onConfirm={() =>
          revoking !== null && revoke.mutate(revoking.id, { onSuccess: focus.afterwards })
        }
        onCloseAutoFocus={focus.onCloseAutoFocus}
      />
    </div>
  );
}
