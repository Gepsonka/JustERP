import { useState } from "react";
import type { FormEvent, JSX } from "react";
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
      setError(caught instanceof Error ? caught.message : "Sharing failed.");
    }
  }

  const canSave = (everyone || userId !== null) && !createShare.isPending;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-label="Share document">
        <DialogHeader>
          <DialogTitle>Share this document</DialogTitle>
          <DialogDescription>
            Shared members read it without any role on {entity}. Sharing needs the{" "}
            <code className="font-mono">share</code> right; you can only grant rights you hold
            yourself unless you are a System Manager.
          </DialogDescription>
        </DialogHeader>
        <div className="flex max-h-56 flex-col gap-1 overflow-y-auto" aria-live="polite">
          <h2 className="text-sm font-medium">Current shares</h2>
          {sharesQuery.isPending && (
            <p role="status" className="text-sm text-muted-foreground">
              Loading shares…
            </p>
          )}
          {sharesQuery.isError && (
            <p role="alert" className="text-sm text-destructive">
              Could not load shares.{" "}
              <Button variant="outline" size="sm" onClick={() => void sharesQuery.refetch()}>
                Retry
              </Button>
            </p>
          )}
          {sharesQuery.data !== undefined && sharesQuery.data.length === 0 && (
            <p className="text-sm text-muted-foreground">Not shared with anyone yet.</p>
          )}
          {(sharesQuery.data ?? []).map((share) => (
            <div
              key={share.id}
              className="flex min-h-[44px] items-center justify-between gap-2 rounded-md border px-3 py-1 text-sm"
            >
              <span className="min-w-0 flex-1 truncate">
                {share.shared_with_user_id === null
                  ? "Everyone in the tenant"
                  : `Member ${share.shared_with_user_id.slice(0, 8)}…`}
                <span className="text-muted-foreground">
                  {" "}
                  — read
                  {share.can_write ? ", write" : ""}
                  {share.can_submit ? ", submit" : ""}
                  {share.can_share ? ", re-share" : ""}
                </span>
              </span>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label="Revoke this share"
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
            Share with everyone in the tenant
          </label>
          {!everyone && (
            <UserPicker
              id="share-user"
              label="Member to share with"
              onPick={(member) => {
                setUserId(member.id);
                setUserLabel(member.label);
              }}
            />
          )}
          {!everyone && userLabel !== "" && (
            <p className="text-xs text-muted-foreground">Sharing with {userLabel}.</p>
          )}
          <fieldset className="flex flex-col gap-1">
            <legend className="text-sm font-medium">Rights (read is always included)</legend>
            {(
              [
                ["share-write", "Write", canWrite, setCanWrite],
                ["share-submit", "Submit", canSubmit, setCanSubmit],
                ["share-reshare", "Re-share", canShare, setCanShare],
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
              Close
            </Button>
            <Button type="submit" disabled={!canSave}>
              <Share2 className="size-4" aria-hidden="true" />
              {createShare.isPending ? "Sharing…" : "Share"}
            </Button>
          </DialogFooter>
        </form>
        <ConfirmDialog
          open={confirmRevoke !== null}
          onOpenChange={(isOpen) => {
            if (!isOpen) setConfirmRevoke(null);
          }}
          title="Revoke this share?"
          description="The recipient loses access outside their roles immediately."
          confirmLabel="Revoke share"
          onConfirm={() => {
            if (confirmRevoke !== null) deleteShare.mutate(confirmRevoke);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}
