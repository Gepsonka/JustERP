import { useSessionStore, useI18n } from "@justerp/engine";
import { clearLinkLabelCache } from "@justerp/ui";
import type { Session as SupabaseSession } from "@supabase/supabase-js";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type JSX,
  type ReactNode,
} from "react";
import { Navigate, useLocation } from "react-router-dom";
import { applyFavicon, clearBrandBlobCache } from "../theme/branding.js";
import { getApi } from "./api.js";
import { getSupabase } from "./supabaseClient.js";

type AuthStatus = "loading" | "signed-in" | "signed-out";

interface AuthContextValue {
  status: AuthStatus;
  email: string | null;
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/** Mirror a Supabase session into the engine session store for API calls. */
async function syncSession(session: SupabaseSession | null): Promise<void> {
  if (session === null) {
    useSessionStore.getState().clearSession();
    return;
  }
  // Seed the access token first: the API client reads it from the store,
  // so `/me` below must see the token before the full session lands.
  // (Without this, every real sign-in 401s and bounces back to `/login`.)
  useSessionStore.getState().setSession({
    tenantId: useSessionStore.getState().tenantId ?? "",
    userId: session.user.id,
    email: session.user.email ?? undefined,
    accessToken: session.access_token,
  });
  const me = await getApi().getMe();
  useSessionStore.getState().setSession({
    tenantId: me.tenant_id,
    userId: me.user_id,
    email: session.user.email ?? undefined,
    accessToken: session.access_token,
    roles: Array.isArray(me.roles) ? me.roles : [],
    platformAdmin: me.platform_admin,
  });
}

export interface AuthProviderProps {
  children: ReactNode;
}

/** Loads the Supabase session once, then tracks auth changes. */
export function AuthProvider({ children }: AuthProviderProps): JSX.Element {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [email, setEmail] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getSupabase()
      .auth.getSession()
      .then(({ data }) => syncSession(data.session))
      .then(() => {
        if (!cancelled) {
          const stored = useSessionStore.getState();
          setEmail(stored.email);
          setStatus(stored.accessToken === null ? "signed-out" : "signed-in");
        }
      })
      .catch(() => {
        if (!cancelled) setStatus("signed-out");
      });
    const { data: listener } = getSupabase().auth.onAuthStateChange((_event, session) => {
      void syncSession(session)
        .catch(() => undefined)
        .then(() => {
          if (!cancelled) {
            const stored = useSessionStore.getState();
            setEmail(stored.email);
            setStatus(session === null ? "signed-out" : "signed-in");
          }
        });
    });
    return () => {
      cancelled = true;
      listener.subscription.unsubscribe();
    };
  }, []);

  const signIn = useCallback(async (mail: string, password: string): Promise<void> => {
    const { data, error } = await getSupabase().auth.signInWithPassword({
      email: mail,
      password,
    });
    if (error !== null) throw new Error(error.message);
    await syncSession(data.session);
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    setEmail(data.session?.user.email ?? null);
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    setStatus(data.session === null ? "signed-out" : "signed-in");
  }, []);

  const signOut = useCallback(async (): Promise<void> => {
    await getSupabase().auth.signOut();
    useSessionStore.getState().clearSession();
    // Session-scoped caches must not leak into the next sign-in: brand
    // blob URLs are revoked (the next tenant must not keep the previous
    // tenant's logo alive) and the favicon link is dropped.
    clearLinkLabelCache();
    clearBrandBlobCache();
    applyFavicon(null);
    setEmail(null);
    setStatus("signed-out");
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({ status, email, signIn, signOut }),
    [status, email, signIn, signOut],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/**
 * Re-read the Supabase session (fresh JWT) after a tenant switch and mirror
 * it into the session store. The access-token hook writes the new
 * `tenant_id` claim when the session refreshes (`ARCHITECTURE.md` §15.1),
 * so the store lands on the new tenant without a full sign-in.
 */
export async function refreshSessionAfterSwitch(): Promise<void> {
  const { data, error } = await getSupabase().auth.refreshSession();
  if (error !== null) throw new Error(error.message);
  await syncSession(data.session);
}

/** Auth state for the shell and login page. Must be used under AuthProvider. */
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (ctx === null) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

export interface RequireAuthProps {
  children: JSX.Element;
}

/** Route guard: anything outside `/login` needs a session. */
export function RequireAuth({ children }: RequireAuthProps): JSX.Element {
  const { t } = useI18n();
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") {
    return <p role="status">{t("auth.require.loading")}</p>;
  }
  if (status === "signed-out") {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return children;
}
