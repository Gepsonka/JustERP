import { useState, type JSX } from "react";
import { Link } from "react-router-dom";
import { Ban, Check, Copy, MoreHorizontal } from "lucide-react";
import { useI18n, type Document } from "@justerp/engine";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  Label,
  StatusBadge,
  Textarea,
} from "@justerp/ui";

/** Lifecycle states (§11): 0 Draft, 1 Submitted, 2 Cancelled. */
export type DocLifecycleStatus = 0 | 1 | 2;

/** Read the engine-managed `docstatus` (null for new/unknown documents). */
export function docStatusOf(doc: Document | undefined): DocLifecycleStatus | null {
  const raw: unknown = doc?.["docstatus"];
  return raw === 0 || raw === 1 || raw === 2 ? raw : null;
}

export interface AmendedFrom {
  id?: string;
  name: string;
}

/**
 * Normalize the `amended_from` marker when set: the read model carries no
 * such column in v0, but an amendment-aware backend (or a fixture) may
 * attach `{ id, name }` or a bare name. Unknown shapes render nothing.
 */
export function amendedFromOf(value: unknown): AmendedFrom | null {
  if (typeof value === "string") {
    return value === "" ? null : { name: value };
  }
  if (typeof value === "object" && value !== null) {
    const record = value as Record<string, unknown>;
    const name = record["name"];
    const id = record["id"];
    if (typeof name === "string" && name !== "") {
      return typeof id === "string" && id !== "" ? { id, name } : { name };
    }
  }
  return null;
}

/** Create one idempotency key per user-confirmed action (retried as-is). */
export function newIdempotencyKey(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return `action-${Date.now()}-${Math.floor(Math.random() * 1_000_000_000)}`;
  }
}

/**
 * Document-state badge for submittable entities (§11): Draft / Submitted /
 * Cancelled from `docstatus`. Workflow state keeps its own badge next to
 * this one; non-submittable entities render nothing.
 */
export function DocStatusBadge({ status }: { status: DocLifecycleStatus }): JSX.Element {
  const { t } = useI18n();
  if (status === 1) {
    return (
      <StatusBadge tone="success" title={`Document state: ${t("form.lifecycle.badge_submitted")}`}>
        {t("form.lifecycle.badge_submitted")}
      </StatusBadge>
    );
  }
  if (status === 2) {
    return (
      <StatusBadge tone="danger" title={`Document state: ${t("form.lifecycle.badge_cancelled")}`}>
        {t("form.lifecycle.badge_cancelled")}
      </StatusBadge>
    );
  }
  return (
    <StatusBadge tone="info" title={`Document state: ${t("form.lifecycle.badge_draft")}`}>
      {t("form.lifecycle.badge_draft")}
    </StatusBadge>
  );
}

/**
 * "Amended from" link for amendment drafts. Links by id when known,
 * otherwise renders the base name as plain text (a name alone cannot
 * address the read endpoint, which keys on id).
 */
export function AmendedFromLink({
  entity,
  value,
}: {
  entity: string;
  value: AmendedFrom;
}): JSX.Element {
  const { t } = useI18n();
  const label = t("form.lifecycle.amended_from", { name: value.name });
  if (value.id !== undefined) {
    return (
      <Link
        to={`/app/${entity}/${encodeURIComponent(value.id)}`}
        className="shrink-0 text-sm text-muted-foreground underline-offset-4 hover:underline"
      >
        {label}
      </Link>
    );
  }
  return <span className="shrink-0 text-sm text-muted-foreground">{label}</span>;
}

export type LifecycleActionName = "submit" | "cancel" | "amend";

interface LifecycleButtonsProps {
  entity: string;
  /** Naming-series name for the confirm titles (falls back to the id). */
  docName: string | null;
  documentId: string;
  docstatus: DocLifecycleStatus;
  /** True while the form holds unsaved edits (submit saves them first). */
  isDirty: boolean;
  /** True when the form currently shows validation errors. */
  hasValidationErrors: boolean;
  /** True while any save/transition/lifecycle request is in flight. */
  busy: boolean;
  /** Run the confirmed action (FormBody owns version, API and refresh). */
  onAction: (action: LifecycleActionName, options?: { reason?: string }) => void;
}

/**
 * Submit / Cancel / Amend buttons with one confirm dialog each (§11).
 * Desktop renders inline buttons; narrow screens get a single
 * "Document actions" menu holding the same entries. Every button keeps
 * a text label (never icon-only) and every dialog traps and restores
 * focus through the shared Dialog.
 */
export function LifecycleButtons({
  entity: _entity,
  docName,
  documentId: _documentId,
  docstatus,
  isDirty,
  hasValidationErrors,
  busy,
  onAction,
}: LifecycleButtonsProps): JSX.Element {
  const { t } = useI18n();
  const [confirm, setConfirm] = useState<LifecycleActionName | null>(null);
  const [reason, setReason] = useState("");
  const displayName = docName ?? _documentId;

  function open(action: LifecycleActionName): void {
    if (busy) return;
    setReason("");
    setConfirm(action);
  }

  function confirmCurrent(): void {
    if (confirm === null) return;
    const action = confirm;
    setConfirm(null);
    if (action === "cancel") {
      const trimmed = reason.trim();
      onAction(action, trimmed === "" ? undefined : { reason: trimmed });
    } else {
      onAction(action);
    }
  }

  const submitDisabledReason =
    hasValidationErrors && docstatus === 0 ? t("form.lifecycle.submit_disabled_invalid") : undefined;
  const showSubmit = docstatus === 0;
  const showCancel = docstatus === 1;
  const showAmend = docstatus === 2;

  const submitButton = showSubmit ? (
    <Button
      type="button"
      variant="default"
      size="sm"
      disabled={busy || hasValidationErrors}
      title={submitDisabledReason}
      onClick={() => open("submit")}
    >
      <Check className="size-4" aria-hidden="true" />
      {t("form.lifecycle.submit")}
    </Button>
  ) : null;
  const cancelButton = showCancel ? (
    <Button
      type="button"
      variant="destructive"
      size="sm"
      disabled={busy}
      onClick={() => open("cancel")}
    >
      <Ban className="size-4" aria-hidden="true" />
      {t("form.lifecycle.cancel")}
    </Button>
  ) : null;
  const amendButton = showAmend ? (
    <Button
      type="button"
      variant="outline"
      size="sm"
      disabled={busy}
      onClick={() => open("amend")}
    >
      <Copy className="size-4" aria-hidden="true" />
      {t("form.lifecycle.amend")}
    </Button>
  ) : null;

  const menuItems =
    (showSubmit ? 1 : 0) + (showCancel ? 1 : 0) + (showAmend ? 1 : 0) > 0 ? (
      <>
        {showSubmit && (
          <DropdownMenuItem
            disabled={busy || hasValidationErrors}
            onSelect={() => open("submit")}
          >
            {t("form.lifecycle.submit")}
          </DropdownMenuItem>
        )}
        {showCancel && (
          <DropdownMenuItem disabled={busy} onSelect={() => open("cancel")}>
            {t("form.lifecycle.cancel")}
          </DropdownMenuItem>
        )}
        {showAmend && (
          <DropdownMenuItem disabled={busy} onSelect={() => open("amend")}>
            {t("form.lifecycle.amend")}
          </DropdownMenuItem>
        )}
      </>
    ) : null;

  return (
    <>
      <div className="hidden flex-wrap items-center gap-2 sm:flex" aria-label={t("form.lifecycle.actions_label")}>
        {submitButton}
        {cancelButton}
        {amendButton}
      </div>
      {menuItems !== null && (
        <div className="sm:hidden">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button type="button" variant="outline" size="sm" disabled={busy}>
                <MoreHorizontal className="size-4" aria-hidden="true" />
                {t("form.lifecycle.actions_label")}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">{menuItems}</DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      <Dialog
        open={confirm !== null}
        onOpenChange={(open) => {
          if (!open) setConfirm(null);
        }}
      >
        <DialogContent
          aria-label={
            confirm === "submit"
              ? t("form.lifecycle.submit_confirm_title", { name: displayName })
              : confirm === "cancel"
                ? t("form.lifecycle.cancel_confirm_title", { name: displayName })
                : confirm === "amend"
                  ? t("form.lifecycle.amend_confirm_title", { name: displayName })
                  : undefined
          }
        >
          <DialogHeader>
            <DialogTitle>
              {confirm === "submit" &&
                t("form.lifecycle.submit_confirm_title", { name: displayName })}
              {confirm === "cancel" &&
                t("form.lifecycle.cancel_confirm_title", { name: displayName })}
              {confirm === "amend" &&
                t("form.lifecycle.amend_confirm_title", { name: displayName })}
            </DialogTitle>
            <DialogDescription>
              {confirm === "submit" && t("form.lifecycle.submit_confirm_body")}
              {confirm === "cancel" && t("form.lifecycle.cancel_confirm_body")}
              {confirm === "amend" && t("form.lifecycle.amend_confirm_body")}
            </DialogDescription>
          </DialogHeader>
          {confirm === "submit" && isDirty && (
            <p className="text-sm text-muted-foreground">
              {t("form.lifecycle.submit_confirm_dirty")}
            </p>
          )}
          {confirm === "cancel" && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="lifecycle-cancel-reason">
                {t("form.lifecycle.cancel_reason_label")}
              </Label>
              <Textarea
                id="lifecycle-cancel-reason"
                value={reason}
                onChange={(event) => setReason(event.target.value)}
                placeholder={t("form.lifecycle.cancel_reason_placeholder")}
                rows={3}
              />
            </div>
          )}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => setConfirm(null)}>
              {t("form.lifecycle.dialog_cancel")}
            </Button>
            <Button
              type="button"
              variant={confirm === "cancel" ? "destructive" : "default"}
              disabled={busy || (confirm === "submit" && hasValidationErrors)}
              onClick={confirmCurrent}
            >
              {confirm === "submit" && t("form.lifecycle.submit_confirm")}
              {confirm === "cancel" && t("form.lifecycle.cancel_confirm")}
              {confirm === "amend" && t("form.lifecycle.amend_confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
