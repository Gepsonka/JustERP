import {
  connectModuleRequests,
  createApiClient,
  useSessionStore,
  type ApiClient,
} from "@justerp/engine";
import { getAuthClient } from "./authClient.js";

let cached: ApiClient | null = null;
let apiLanguage: string | null = null;

/** What the session does about a refused token (`session.ts` connects itself). */
interface SessionLink {
  /** A newer token for the same user and tenant, or null; rejects when either changed. */
  renewToken: (refused: string, isWrite: boolean) => Promise<string | null>;
  /** The tenant is suspended: every request in it is refused. */
  tenantSuspended: (refused: string) => void;
  /** Settles when the suspension ends: whether what was refused may be asked again. */
  whenReopened: (refused: string) => Promise<boolean>;
  /** True when the page must stay although the API refuses its token. */
  keepsPage: () => boolean;
}

let session: SessionLink | null = null;

export function connectSession(link: SessionLink): void {
  session = link;
}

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
 * Shared metadata/resource client, also behind the modules' requests. Uses a relative `/api` base URL so the
 * Vite dev proxy (and same-origin deployments) need no extra config; the
 * access token comes from the mirrored session store. A 401 first renews the
 * token; when that does not help, it signs the user out of the auth sidecar
 * too and returns to `/login`, unless unsaved input keeps the page.
 */
export function getApi(): ApiClient {
  if (cached !== null) return cached;
  cached = createApiClient({
    baseUrl: "",
    getToken: () => useSessionStore.getState().accessToken,
    getLanguage: () => apiLanguage,
    renewToken: (refused, isWrite) =>
      session?.renewToken(refused, isWrite) ?? Promise.resolve(null),
    onTenantSuspended: (refused) => session?.tenantSuspended(refused),
    whenReopened: (refused) => session?.whenReopened(refused) ?? Promise.resolve(false),
    onUnauthorized: () => {
      if (session?.keepsPage() === true) return;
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
  // Module pages send through this client, and share what it does about a 401.
  connectModuleRequests(cached);
  return cached;
}
