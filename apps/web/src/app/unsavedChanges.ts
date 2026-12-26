import { useEffect, useId, useSyncExternalStore } from "react";

/** Forms on screen that hold input the server does not have. */
const owners = new Set<string>();
/** What the user asked for and has to confirm first (signing out, say). */
let pendingLeave: (() => void) | null = null;
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

function setPendingLeave(leave: (() => void) | null): void {
  pendingLeave = leave;
  notify();
}

export function subscribeToUnsavedChanges(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The step waiting for the user's confirmation, or null. */
export function usePendingLeave(): (() => void) | null {
  return useSyncExternalStore(subscribeToUnsavedChanges, () => pendingLeave);
}

export function cancelPendingLeave(): void {
  setPendingLeave(null);
}

export function hasUnsavedChanges(): boolean {
  return owners.size > 0;
}

export function useHasUnsavedChanges(): boolean {
  return useSyncExternalStore(subscribeToUnsavedChanges, hasUnsavedChanges);
}

/** Ask before the page is left while `dirty` is true. */
export function useUnsavedChanges(dirty: boolean): void {
  const owner = useId();
  useEffect(() => {
    if (!dirty) return;
    owners.add(owner);
    notify();
    return () => {
      owners.delete(owner);
      notify();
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
