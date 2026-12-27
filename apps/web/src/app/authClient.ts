import { createAuthClient } from "better-auth/react";
import { isSignOutPending, onPendingSignOut, setSignOutPending } from "./pendingSignOut.js";

/**
 * Path of the auth sidecar's public endpoints. The web origin forwards it
 * to the sidecar (Vite proxy in development, the reverse proxy in
 * production), so the session cookie stays first-party and httpOnly.
 */
export const AUTH_BASE_PATH = "/auth";

/** A sign-out without an answer is repeated, and a sign-in waits for it: no hanging for minutes. */
const SIGN_OUT_TIMEOUT_MS = 10_000;
/** Why a sign-out is broken off: another tab got the confirmation. */
const CONFIRMED_ELSEWHERE = "confirmed elsewhere";

/** The signed-in identity as the sidecar reports it. */
export interface AuthUser {
  id: string;
  email: string;
}

/** An access token (JWT for the API) and when it expires (epoch ms). */
export interface AccessToken {
  token: string;
  expiresAt: number;
}

/**
 * The sign-in surface the app uses, over BetterAuth's client. Errors are
 * thrown as `Error` with the sidecar's message, so callers stay small.
 */
export interface AuthClient {
  /** The current session's user; null when signed out, also while the service has yet to confirm it. */
  getUser(): Promise<AuthUser | null>;
  signIn(email: string, password: string): Promise<AuthUser>;
  /** Rejects unless the service has confirmed it; until then the sign-out stays pending. */
  signOut(): Promise<void>;
  /** A fresh access token for the API (claims re-read from the kernel). */
  accessToken(): Promise<AccessToken>;
  changePassword(currentPassword: string, newPassword: string): Promise<void>;
  /** Sends a confirmation link to the new address; the change applies once it is followed. */
  changeEmail(newEmail: string): Promise<void>;
  /** Sets a new password with the token from a recovery email (invitations use `acceptInvitation`). */
  resetPassword(token: string, newPassword: string): Promise<void>;
  /**
   * Redeems an invitation link: the sidecar finds the invitee from the token,
   * sets the password and signs them in (the address is never typed or sent).
   */
  acceptInvitation(token: string, newPassword: string): Promise<AuthUser>;
}

/** A refusal or failure of the sidecar, or of the proxy in front of it. */
export class AuthServiceError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "AuthServiceError";
    this.status = status;
  }
}

interface Failure {
  status: number;
  message?: string | undefined;
  statusText?: string | undefined;
}

function raise(error: Failure, fallback: string): never {
  throw new AuthServiceError(error.status, error.message ?? error.statusText ?? fallback);
}

/** The payload of a JWT (no verification: the API verifies; the app only reads). */
export function tokenPayload(token: string): Record<string, unknown> {
  try {
    const payload = token.split(".")[1] ?? "";
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const parsed: unknown = JSON.parse(json);
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/** Expiry (epoch ms) from a JWT's `exp` claim; one hour from now when unreadable. */
export function tokenExpiry(token: string): number {
  const exp = tokenPayload(token).exp;
  return typeof exp === "number" ? exp * 1000 : Date.now() + 60 * 60 * 1000;
}

/** The tenant a token works for, or null (users without a membership get none). */
export function tokenTenant(token: string): string | null {
  const tenant = tokenPayload(token).tenant_id;
  return typeof tenant === "string" && tenant !== "" ? tenant : null;
}

/** The user a token is for, or null when it does not say. */
export function tokenUser(token: string): string | null {
  const user = tokenPayload(token).sub;
  return typeof user === "string" && user !== "" ? user : null;
}

function createClient(): AuthClient {
  const client = createAuthClient({
    baseURL: `${window.location.origin}${AUTH_BASE_PATH}`,
    fetchOptions: { credentials: "include" },
  });

  async function endSession(): Promise<void> {
    setSignOutPending(true);
    const request = new AbortController();
    const timer = setTimeout(() => request.abort(), SIGN_OUT_TIMEOUT_MS);
    // Confirmed in another tab: a late answer here would delete the cookie of
    // whoever has signed in since.
    const stopListening = onPendingSignOut(() => {
      if (!isSignOutPending()) request.abort(CONFIRMED_ELSEWHERE);
    });
    try {
      const { error } = await client.signOut({ fetchOptions: { signal: request.signal } });
      if (error !== null) raise(error, "Sign-out failed");
    } catch (caught) {
      if (request.signal.reason === CONFIRMED_ELSEWHERE) return;
      throw caught;
    } finally {
      clearTimeout(timer);
      stopListening();
    }
    setSignOutPending(false);
  }

  let ending: Promise<void> | null = null;
  /** Everybody who asks at the same time waits for the same answer. */
  function signOut(): Promise<void> {
    ending ??= Promise.resolve()
      .then(endSession)
      .finally(() => (ending = null));
    return ending;
  }

  /** Before somebody signs in: a late sign-out would end their session instead of the old one. */
  async function finishSignOut(): Promise<void> {
    if (isSignOutPending()) await signOut();
  }

  return {
    signOut,
    async getUser() {
      if (isSignOutPending()) return null;
      const { data, error } = await client.getSession();
      if (error !== null) raise(error, "Could not read the session");
      // Asked again: another tab may have signed out meanwhile.
      if (data === null || isSignOutPending()) return null;
      return { id: data.user.id, email: data.user.email };
    },
    async signIn(email, password) {
      await finishSignOut();
      const { data, error } = await client.signIn.email({ email, password });
      if (error !== null) raise(error, "Sign-in failed");
      return { id: data.user.id, email: data.user.email };
    },
    async accessToken() {
      const { data, error } = await client.$fetch<{ token: string }>("/token", { method: "GET" });
      if (error !== null) raise(error, "Could not get an access token");
      return { token: data.token, expiresAt: tokenExpiry(data.token) };
    },
    async changePassword(currentPassword, newPassword) {
      const { error } = await client.changePassword({
        currentPassword,
        newPassword,
        revokeOtherSessions: true,
      });
      if (error !== null) raise(error, "The password could not be changed");
    },
    async changeEmail(newEmail) {
      const { error } = await client.changeEmail({
        newEmail,
        callbackURL: `${window.location.origin}/app/profile`,
      });
      if (error !== null) raise(error, "The email address could not be changed");
    },
    async acceptInvitation(token, newPassword) {
      await finishSignOut();
      const { data, error } = await client.$fetch<{ user: AuthUser }>("/invitation/set-password", {
        method: "POST",
        body: { token, newPassword },
      });
      if (error !== null) raise(error, "The password could not be set");
      return data.user;
    },
    async resetPassword(token, newPassword) {
      const { error } = await client.resetPassword({ token, newPassword });
      if (error !== null) raise(error, "The password could not be set");
    },
  };
}

let cached: AuthClient | null = null;

/** Shared auth client (BetterAuth sidecar). */
export function getAuthClient(): AuthClient {
  cached ??= createClient();
  return cached;
}
