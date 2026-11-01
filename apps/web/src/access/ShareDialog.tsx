import { useState } from "react";
import type { FormEvent, JSX } from "react";
import { formatList, useI18n } from "@justerp/engine";
import {
  Button,
  Checkbox,
  ConfirmDialog,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Label,
} from "@justerp/ui";
import { Share2, Trash2 } from "lucide-react";
import { UserPicker } from "./UserPicker.js";
import { useCreateShare, useDeleteShare, useShares } from "./useAccess.js";

/**
 * Share dialog (issue #92, slice 2): share one document with a member —
 * or with the whole tenant — granting read plus optional write, submit
 * and re-share rights outside their roles. Lists current shares and
 * revokes with confirm. Rendered from the record form's More actions menu
 * whenever the caller holds the `share` right there.
 */
export function ShareDialog({
  entity,
  documentId,
  open,
  onOpenChange,
}: {
  entity: string;
  documentId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): JSX.Element {
  const { t, language } = useI18n();
  const sharesQuery = useShares(entity, documentId);
  const createShare = useCreateShare(entity, documentId);
  const deleteShare = useDeleteShare(entity, documentId);
  const [userId, setUserId] = useState<string | null>(null);
  const [userLabel, setUserLabel] = useState("");
  const [everyone, setEveryone] = useState(false);
  const [canWrite, setCanWrite] = useState(false);
  const [canSubmit, setCanSubmit] = useState(false);
  const [canShare, setCanShare] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmRevoke, setConfirmRevoke] = useState<string | null>(null);

  async function onSubmit(event: FormEvent): Promise<void> {
    event.preventDefault();
    setError(null);
    try {
      await createShare.mutateAsync({
        shared_with_user_id: everyone ? null : userId,
        can_write: canWrite,
        can_submit: canSubmit,
        can_share: canShare,
      });
      setUserId(null);
      setUserLabel("");
      setEveryone(false);
      setCanWrite(false);
      setCanSubmit(false);
      setCanShare(false);
    } catch (caught) {
      setError(
        caught instanceof Error && caught.message !== ""
          ? caught.message
          : t("access.share.save_failed"),
      );
    }
  }

  const canSave = (everyone || userId !== null) && !createShare.isPending;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label={t("access.share.dialog_label")}>
        <DialogHeader>
          <DialogTitle>{t("access.share.title")}</DialogTitle>
          <DialogDescription>{t("access.share.hint", { entity })}</DialogDescription>
        </DialogHeader>
        <div className="flex max-h-56 flex-col gap-1 overflow-y-auto" aria-live="polite">
          <h2 className="text-sm font-medium">{t("access.share.current")}</h2>
          {sharesQuery.isPending && (
            <p role="status" className="text-sm text-muted-foreground">
              {t("access.share.loading")}
            </p>
          )}
          {sharesQuery.isError && (
            <p role="alert" className="text-sm text-destructive">
              {t("access.share.load_failed")}{" "}
              <Button variant="outline" size="sm" onClick={() => void sharesQuery.refetch()}>
                {t("access.common.retry")}
              </Button>
            </p>
          )}
          {sharesQuery.data !== undefined && sharesQuery.data.length === 0 && (
            <p className="text-sm text-muted-foreground">{t("access.share.empty")}</p>
          )}
          {(sharesQuery.data ?? []).map((share) => (
            <div
              key={share.id}
              className="flex min-h-[44px] items-center justify-between gap-2 rounded-md border px-3 py-1 text-sm"
            >
              <span className="min-w-0 flex-1 truncate">
                {share.shared_with_user_id === null
                  ? t("access.share.everyone")
                  : t("access.share.member_short", {
                      shortId: share.shared_with_user_id.slice(0, 8),
                    })}
                <span className="text-muted-foreground">
                  {" "}
                  {t("access.share.rights_summary", {
                    rights: formatList(
                      [
                        t("access.share.right_read"),
                        ...(share.can_write ? [t("access.share.right_write")] : []),
                        ...(share.can_submit ? [t("access.share.right_submit")] : []),
                        ...(share.can_share ? [t("access.share.right_reshare")] : []),
                      ],
                      language,
                    ),
                  })}
                </span>
              </span>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={t("access.share.revoke_label")}
                disabled={deleteShare.isPending}
                onClick={() => setConfirmRevoke(share.id)}
              >
                <Trash2 className="size-4" aria-hidden="true" />
              </Button>
            </div>
          ))}
        </div>
        <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-3">
          <label
            htmlFor="share-everyone"
            className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
          >
            <Checkbox
              id="share-everyone"
              checked={everyone}
              onCheckedChange={(checked) => setEveryone(checked === true)}
            />
            {t("access.share.everyone_label")}
          </label>
          {!everyone && (
            <UserPicker
              id="share-user"
              label={t("access.share.member_label")}
              onPick={(member) => {
                setUserId(member.id);
                setUserLabel(member.label);
              }}
            />
          )}
          {!everyone && userLabel !== "" && (
            <p className="text-xs text-muted-foreground">
              {t("access.share.sharing_with", { label: userLabel })}
            </p>
          )}
          <fieldset className="flex flex-col gap-1">
            <legend className="text-sm font-medium">{t("access.share.rights_legend")}</legend>
            {(
              [
                ["share-write", t("access.share.right_write"), canWrite, setCanWrite],
                ["share-submit", t("access.share.right_submit"), canSubmit, setCanSubmit],
                ["share-reshare", t("access.share.right_reshare"), canShare, setCanShare],
              ] as const
            ).map(([id, label, value, set]) => (
              <label
                key={id}
                htmlFor={id}
                className="flex min-h-[44px] cursor-pointer items-center gap-2 text-sm"
              >
                <Checkbox
                  id={id}
                  checked={value}
                  onCheckedChange={(checked) => set(checked === true)}
                />
                {label}
              </label>
            ))}
          </fieldset>
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("access.common.close")}
            </Button>
            <Button type="submit" disabled={!canSave}>
              <Share2 className="size-4" aria-hidden="true" />
              {createShare.isPending ? t("access.share.sharing") : t("access.share.submit")}
            </Button>
          </DialogFooter>
        </form>
        <ConfirmDialog
          open={confirmRevoke !== null}
          onOpenChange={(isOpen) => {
            if (!isOpen) setConfirmRevoke(null);
          }}
          title={t("access.share.revoke_title")}
          description={t("access.share.revoke_description")}
          confirmLabel={t("access.share.revoke_confirm")}
          onConfirm={() => {
            if (confirmRevoke !== null) deleteShare.mutate(confirmRevoke);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}
