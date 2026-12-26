import { useI18n } from "@justerp/engine";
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
import { Ban, Check, Copy, ListChecks } from "lucide-react";
import { useRef, useState, type JSX, type MouseEvent } from "react";
import type { DocLifecycleStatus } from "./useDocumentActions.js";

export type LifecycleActionName = "submit" | "cancel" | "amend";

/**
 * Document-state badge for submittable entities (§11): Draft / Submitted /
 * Cancelled from `docstatus`. Workflow state keeps its own badge next to
 * this one; non-submittable entities render nothing.
 */
export function DocStatusBadge({ status }: { status: DocLifecycleStatus }): JSX.Element {
  const { t } = useI18n();
  const label =
    status === 1
      ? t("form.lifecycle.badge_submitted")
      : status === 2
        ? t("form.lifecycle.badge_cancelled")
        : t("form.lifecycle.badge_draft");
  return (
    <StatusBadge
      tone={status === 1 ? "success" : status === 2 ? "danger" : "info"}
      title={t("form.lifecycle.doc_state", { state: label })}
    >
      {label}
    </StatusBadge>
  );
}

interface LifecycleButtonsProps {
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
  /** Run the confirmed action (the document hook owns version and refresh). */
  onAction: (action: LifecycleActionName, options?: { reason?: string }) => void;
}

interface DialogCopy {
  title: string;
  body: string;
  confirmLabel: string;
  destructive: boolean;
}

function dialogCopy(
  t: (key: string, args?: Record<string, unknown>) => string,
  action: LifecycleActionName,
  displayName: string,
): DialogCopy {
  switch (action) {
    case "submit":
      return {
        title: t("form.lifecycle.submit_confirm_title", { name: displayName }),
        body: t("form.lifecycle.submit_confirm_body"),
        confirmLabel: t("form.lifecycle.submit_confirm"),
        destructive: false,
      };
    case "cancel":
      return {
        title: t("form.lifecycle.cancel_confirm_title", { name: displayName }),
        body: t("form.lifecycle.cancel_confirm_body"),
        confirmLabel: t("form.lifecycle.cancel_confirm"),
        destructive: true,
      };
    case "amend":
      return {
        title: t("form.lifecycle.amend_confirm_title", { name: displayName }),
        body: t("form.lifecycle.amend_confirm_body"),
        confirmLabel: t("form.lifecycle.amend_confirm"),
        destructive: false,
      };
  }
}

/**
 * Submit / Cancel / Amend with one confirm dialog each (§11).
 * Desktop renders inline buttons; narrow screens get a single
 * "Document actions" menu holding the same entries. Every button keeps
 * a text label (never icon-only). The opener regains focus when the
 * dialog closes; after a confirmed action the hook moves focus to the
 * status region instead (the clicked button unmounts with the state).
 */
export function LifecycleButtons({
  docName,
  documentId,
  docstatus,
  isDirty,
  hasValidationErrors,
  busy,
  onAction,
}: LifecycleButtonsProps): JSX.Element {
  const { t } = useI18n();
  const [confirm, setConfirm] = useState<LifecycleActionName | null>(null);
  // The dialog title and body keep showing the last action while the
  // close animation runs (confirm clears immediately on confirm).
  const [lastConfirm, setLastConfirm] = useState<LifecycleActionName | null>(null);
  const [reason, setReason] = useState("");
  const opener = useRef<HTMLButtonElement | null>(null);
  const displayName = docName ?? documentId;
  const shown = confirm ?? lastConfirm;

  function open(action: LifecycleActionName, event: MouseEvent<HTMLButtonElement>): void {
    if (busy) return;
    opener.current = event.currentTarget;
    setReason("");
    setLastConfirm(action);
    setConfirm(action);
  }

  function close(): void {
    setConfirm(null);
  }

  function openFromMenu(action: LifecycleActionName): void {
    if (busy) return;
    setReason("");
    setLastConfirm(action);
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

  const copy = shown !== null ? dialogCopy(t, shown, displayName) : null;
  const submitDisabled = busy || hasValidationErrors;
  const submitDisabledReason = hasValidationErrors
    ? t("form.lifecycle.submit_disabled_invalid")
    : undefined;
  const showSubmit = docstatus === 0;
  const showCancel = docstatus === 1;
  const showAmend = docstatus === 2;

  function actionButton(action: LifecycleActionName): JSX.Element | null {
    if (action === "submit" && !showSubmit) return null;
    if (action === "cancel" && !showCancel) return null;
    if (action === "amend" && !showAmend) return null;
    const disabled = action === "submit" ? submitDisabled : busy;
    return (
      <Button
        type="button"
        variant={action === "submit" ? "default" : action === "cancel" ? "destructive" : "outline"}
        size="sm"
        disabled={disabled}
        {...(action === "submit" && submitDisabledReason !== undefined
          ? { title: submitDisabledReason, "aria-describedby": "lifecycle-submit-reason" }
          : {})}
        onClick={(event) => open(action, event)}
      >
        {action === "submit" ? (
          <Check className="size-4" aria-hidden="true" />
        ) : action === "cancel" ? (
          <Ban className="size-4" aria-hidden="true" />
        ) : (
          <Copy className="size-4" aria-hidden="true" />
        )}
        {action === "submit"
          ? t("form.lifecycle.submit")
          : action === "cancel"
            ? t("form.lifecycle.cancel")
            : t("form.lifecycle.amend")}
      </Button>
    );
  }

  return (
    <>
      <div
        role="group"
        aria-label={t("form.lifecycle.actions_label")}
        className="hidden flex-wrap items-center gap-2 sm:flex"
      >
        {actionButton("submit")}
        {actionButton("cancel")}
        {actionButton("amend")}
        {submitDisabledReason !== undefined && (
          <span id="lifecycle-submit-reason" className="sr-only">
            {submitDisabledReason}
          </span>
        )}
      </div>
      {(showSubmit || showCancel || showAmend) && (
        <div className="sm:hidden">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button type="button" variant="outline" size="sm" disabled={busy}>
                <ListChecks className="size-4" aria-hidden="true" />
                {t("form.lifecycle.actions_label")}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {showSubmit && (
                <DropdownMenuItem disabled={submitDisabled} onSelect={() => openFromMenu("submit")}>
                  {t("form.lifecycle.submit")}
                </DropdownMenuItem>
              )}
              {showCancel && (
                <DropdownMenuItem disabled={busy} onSelect={() => openFromMenu("cancel")}>
                  {t("form.lifecycle.cancel")}
                </DropdownMenuItem>
              )}
              {showAmend && (
                <DropdownMenuItem disabled={busy} onSelect={() => openFromMenu("amend")}>
                  {t("form.lifecycle.amend")}
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      <Dialog
        open={confirm !== null}
        onOpenChange={(open) => {
          if (!open) close();
        }}
      >
        <DialogContent
          aria-label={copy?.title}
          onCloseAutoFocus={(event) => {
            // Radix has no trigger to restore (controlled dialog): put
            // focus back on the opener, or leave the hook's status-region
            // focus alone when the button unmounted with the new state.
            const focused = document.activeElement;
            if (
              focused !== null &&
              focused !== document.body &&
              event.currentTarget instanceof HTMLElement &&
              !event.currentTarget.contains(focused)
            ) {
              // The action failed and the focus is on the problem already.
              event.preventDefault();
            } else if (opener.current?.isConnected) {
              event.preventDefault();
              opener.current.focus();
            }
          }}
        >
          <DialogHeader>
            <DialogTitle>{copy?.title}</DialogTitle>
            <DialogDescription>{copy?.body}</DialogDescription>
          </DialogHeader>
          {isDirty && (shown === "submit" || shown === "cancel") && (
            <p className="text-sm text-muted-foreground">
              {shown === "submit"
                ? t("form.lifecycle.submit_confirm_dirty")
                : t("form.lifecycle.cancel_confirm_dirty")}
            </p>
          )}
          {shown === "cancel" && (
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
                maxLength={10000}
              />
            </div>
          )}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={close}>
              {t("form.lifecycle.dialog_cancel")}
            </Button>
            <Button
              type="button"
              variant={copy?.destructive === true ? "destructive" : "default"}
              disabled={busy || (shown === "submit" && submitDisabled)}
              onClick={confirmCurrent}
            >
              {copy?.confirmLabel}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
