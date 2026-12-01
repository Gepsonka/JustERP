import { createApiClient, useSessionStore, type ApiClient } from "@justerp/engine";
import { getAuthClient } from "./authClient.js";

let cached: ApiClient | null = null;
let apiLanguage: string | null = null;

/** Keep API requests in the shell's render language (issue #64). */
export function setApiLanguage(language: string | null): void {
  apiLanguage = language;
}

/** Where `/login` returns after a successful sign-in (same-origin path). */
export const DEFAULT_AFTER_LOGIN = "/app/core.Company";

/**
 * Accept only a same-origin absolute path (`/app/...`); anything else
 * (absolute URLs, `//host`, javascript:) falls back to null so a crafted
 * `?next=` can never become an open redirect.
 */
export function safeNextPath(raw: string | null): string | null {
  if (raw === null || !raw.startsWith("/") || raw.startsWith("//")) return null;
  if (raw.includes(":") || raw.includes("\\")) return null;
  return raw;
}

/**
 * Shared metadata/resource client. Uses a relative `/api` base URL so the
 * Vite dev proxy (and same-origin deployments) need no extra config; the
 * access token comes from the mirrored session store. A 401 signs the user
 * out of the auth sidecar too, then returns to `/login`.
 */
export function getApi(): ApiClient {
  if (cached !== null) return cached;
  cached = createApiClient({
    baseUrl: "",
    getToken: () => useSessionStore.getState().accessToken,
    getLanguage: () => apiLanguage,
    onUnauthorized: () => {
      void getAuthClient()
        .signOut()
        .catch(() => undefined)
        .finally(() => {
          useSessionStore.getState().clearSession();
          if (window.location.pathname !== "/login") {
            // Full page load: router state would be lost, so carry the
            // original path in `?next=` for the post-sign-in return.
            const next = encodeURIComponent(window.location.pathname + window.location.search);
            window.location.assign(`/login?next=${next}`);
          }
        });
    },
  });
  return cached;
}
