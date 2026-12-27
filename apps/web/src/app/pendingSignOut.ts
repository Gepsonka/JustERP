/**
 * Remembers that somebody signed out until the sign-in service has confirmed
 * it. The page is cleared at once, but the cookie works until then, and
 * without this a reload on a shared computer would sign them in again (#521).
 * Stored, because it has to outlive the page and concerns every tab.
 */
import { useSyncExternalStore } from "react";

export const PENDING_SIGN_OUT_KEY = "justerp-sign-out-pending";

type Listener = (elsewhere: boolean) => void;

const listeners = new Set<Listener>();
/** Stands in for the storage where that is blocked. */
let pendingHere = false;

export function isSignOutPending(): boolean {
  try {
    return window.localStorage.getItem(PENDING_SIGN_OUT_KEY) !== null;
  } catch {
    return pendingHere;
  }
}

export function setSignOutPending(pending: boolean): void {
  pendingHere = pending;
  try {
    if (pending) window.localStorage.setItem(PENDING_SIGN_OUT_KEY, "1");
    else window.localStorage.removeItem(PENDING_SIGN_OUT_KEY);
  } catch {
    // Storage blocked: this tab still knows.
  }
  for (const listener of listeners) listener(false);
}

/** Hear of a change made here or `elsewhere`, in another tab. Returns the stop function. */
export function onPendingSignOut(listener: Listener): () => void {
  const onStorage = (): void => listener(true);
  listeners.add(listener);
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

export function useSignOutPending(): boolean {
  return useSyncExternalStore(onPendingSignOut, isSignOutPending);
}
