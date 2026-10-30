import { createApiClient, useSessionStore, type ApiClient } from "@justerp/engine";
import { getSupabase } from "./supabaseClient.js";

let cached: ApiClient | null = null;

/**
 * Shared metadata/resource client. Uses a relative `/api` base URL so the
 * Vite dev proxy (and same-origin deployments) need no extra config; the
 * access token comes from the mirrored session store. A 401 signs the user
 * out of Supabase too, then returns to `/login`.
 */
export function getApi(): ApiClient {
  if (cached !== null) return cached;
  cached = createApiClient({
    baseUrl: "",
    getToken: () => useSessionStore.getState().accessToken,
    onUnauthorized: () => {
      void getSupabase()
        .auth.signOut()
        .finally(() => {
          useSessionStore.getState().clearSession();
          if (window.location.pathname !== "/login") {
            window.location.assign("/login");
          }
        });
    },
  });
  return cached;
}
