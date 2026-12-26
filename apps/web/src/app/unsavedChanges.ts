import { useEffect, useId, useSyncExternalStore } from "react";

/** Forms on screen that hold input the server does not have. */
const owners = new Set<string>();
/** What the user asked for and has to confirm first (signing out, say). */
let pendingLeave: (() => void) | null = null;
const listeners = new Set<() => void>();

function setPendingLeave(leave: (() => void) | null): void {
  pendingLeave = leave;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The step waiting for the user's confirmation, or null. */
export function usePendingLeave(): (() => void) | null {
  return useSyncExternalStore(subscribe, () => pendingLeave);
}

export function cancelPendingLeave(): void {
  setPendingLeave(null);
}

export function hasUnsavedChanges(): boolean {
  return owners.size > 0;
}

/** Ask before the page is left while `dirty` is true. */
export function useUnsavedChanges(dirty: boolean): void {
  const owner = useId();
  useEffect(() => {
    if (!dirty) return;
    owners.add(owner);
    return () => {
      owners.delete(owner);
    };
  }, [owner, dirty]);
}

/** The input is saved, or may go: the next navigation does not ask. */
export function forgetUnsavedChanges(): void {
  owners.clear();
  setPendingLeave(null);
}

/** Run something that leaves the page, after a confirmation if input would be lost. */
export function leaveSafely(leave: () => void): void {
  if (hasUnsavedChanges()) setPendingLeave(leave);
  else leave();
}
