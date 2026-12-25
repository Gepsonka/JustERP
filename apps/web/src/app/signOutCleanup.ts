import { useUiStore } from "@justerp/engine";
import type { QueryClient } from "@tanstack/react-query";
import { clearStaticCaches } from "../pwa/appUpdate.js";
import { applyTenantTheme } from "../theme/tenantTheme.js";

/** Settings of the device, not of a person: the sign-in page keeps using them. */
const DEVICE_KEYS = new Set(["justerp-theme", "justerp-language"]);

function clearStoredChoices(): void {
  try {
    for (const key of Object.keys(window.localStorage)) {
      if (key.startsWith("justerp") && !DEVICE_KEYS.has(key)) window.localStorage.removeItem(key);
    }
  } catch {
    // Storage blocked: nothing was stored either.
  }
}

/**
 * Leave nothing of the signed-out user on a shared device. An installed app
 * is not reloaded between users, so records in memory have to go too, not
 * only what is stored (company theme, per-user view choices, app files).
 */
export async function clearUserTraces(queryClient: QueryClient): Promise<void> {
  // Cancel first: an answer still under way would refill the cache.
  await queryClient.cancelQueries();
  queryClient.clear();
  useUiStore.getState().clearToasts();
  clearStoredChoices();
  applyTenantTheme("", null);
  await clearStaticCaches();
}
