import { useUiStore, forgetUnsavedChanges } from "@justerp/engine";
import { clearLinkLabelCache, toast } from "@justerp/ui";
import type { QueryClient } from "@tanstack/react-query";
import { clearStaticCaches } from "../pwa/appUpdate.js";
import { applyFavicon, clearBrandBlobCache } from "../theme/branding.js";
import { applyTenantTheme, readLastTenant } from "../theme/tenantTheme.js";
import { PENDING_SIGN_OUT_KEY } from "./pendingSignOut.js";

/** Settings of the device, not of a person, and a sign-out that still has to be confirmed. */
const DEVICE_KEYS = new Set(["justerp-theme", "justerp-language", PENDING_SIGN_OUT_KEY]);

function clearStoredChoices(): void {
  try {
    for (const key of Object.keys(window.localStorage)) {
      if (key.startsWith("justerp") && !DEVICE_KEYS.has(key)) window.localStorage.removeItem(key);
    }
  } catch {
    // Storage blocked: nothing was stored either.
  }
}

/** Whether a session left something behind that nobody cleared (it expired, say). */
export function hasUserTraces(): boolean {
  return readLastTenant() !== null;
}

/** Requests still under way go with their queries and can not refill the cache. */
export function clearTenantRecords(queryClient: QueryClient): void {
  queryClient.clear();
  clearLinkLabelCache();
}

/**
 * Leave nothing of the signed-out user on a shared device. An installed app
 * is not reloaded between users, so records in memory have to go too, not
 * only what is stored (company theme, per-user view choices, app files).
 */
export async function clearUserTraces(queryClient: QueryClient): Promise<void> {
  clearTenantRecords(queryClient);
  // Brand blob URLs are revoked: the next company must not keep this logo.
  clearBrandBlobCache();
  applyFavicon(null);
  forgetUnsavedChanges();
  useUiStore.getState().clearToasts();
  // Those on screen would come back with the next user's shell.
  toast.dismiss();
  clearStoredChoices();
  applyTenantTheme("", null);
  await clearStaticCaches();
}
