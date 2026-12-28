/**
 * Engine-only admin endpoints under `/internal/v1` (server to server).
 *
 * The kernel calls these to invite and provision users, send recovery
 * mail, read contact facts (one user, a batch by id, or by address), list
 * and revoke the sessions of a user, and change an email or password. The
 * identity tables live in their own database that only this sidecar
 * connects to, so these endpoints are the engine's only way to read them. They are authenticated with the shared
 * `AUTH_INTERNAL_SECRET` (bearer), refused outright while it is unset,
 * and never routed to browsers: the web proxies forward only the public
 * BetterAuth prefix.
 */
import { timingSafeEqual } from "node:crypto";
import { generateId } from "better-auth";
import { INVITATION_LINK_SECONDS, passwordLink, type Auth } from "./auth.ts";
import type { AuthSettings } from "./config.ts";
import { invitationIdentifier, purgeInvitationTokens } from "./invitation.ts";
import { MailUnavailableError, templates, type Mailer } from "./mailer.ts";
import { MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, validPasswordLength } from "./passwords.ts";

export const INTERNAL_PREFIX = "/internal/v1";

/** Most ids one `POST /users/lookup` accepts. */
export const MAX_LOOKUP_IDS = 1000;

/** Most active sessions `GET /users/{id}/sessions` lists. */
export const MAX_LISTED_SESSIONS = 1000;

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export interface InternalResponse {
  status: number;
  body?: unknown;
}

export interface InternalRequest {
  method: string;
  path: string;
  authorization: string | undefined;
  body: unknown;
}

interface IdentityUser {
  id: string;
  email: string;
  emailVerified: boolean;
  createdAt: Date;
  lastSignInAt?: Date | null;
}

interface IdentitySession {
  id: string;
  createdAt: Date;
  updatedAt: Date;
  expiresAt: Date;
  ipAddress?: string | null;
  userAgent?: string | null;
}

export interface InternalDependencies {
  auth: Auth;
  settings: AuthSettings;
  mailer: Mailer | null;
}

function json(status: number, body?: unknown): InternalResponse {
  return body === undefined ? { status } : { status, body };
}

function problem(status: number, code: string, detail: string): InternalResponse {
  return json(status, { code, detail });
}

/** Constant-time bearer check; an unset secret refuses every call. */
export function authorized(secret: string, header: string | undefined): boolean {
  if (secret === "" || header === undefined) return false;
  const [scheme, token] = header.split(" ", 2);
  if (scheme?.toLowerCase() !== "bearer" || token === undefined) return false;
  const expected = Buffer.from(secret);
  const given = Buffer.from(token.trim());
  return expected.length === given.length && timingSafeEqual(expected, given);
}

function field(body: unknown, name: string): unknown {
  return typeof body === "object" && body !== null
    ? (body as Record<string, unknown>)[name]
    : undefined;
}

function emailField(body: unknown): string | null {
  const raw = field(body, "email");
  if (typeof raw !== "string") return null;
  const email = raw.trim().toLowerCase();
  return email.length <= 320 && EMAIL_PATTERN.test(email) ? email : null;
}

function passwordField(body: unknown): string | null | undefined {
  const raw = field(body, "password");
  if (raw === undefined || raw === null) return undefined;
  return typeof raw === "string" && validPasswordLength(raw) ? raw : null;
}

const PASSWORD_PROBLEM_DETAIL = `password needs ${MIN_PASSWORD_LENGTH} to ${MAX_PASSWORD_LENGTH} characters`;

function passwordProblem(): InternalResponse {
  return problem(422, "invalid_password", PASSWORD_PROBLEM_DETAIL);
}

function userExists(): InternalResponse {
  return problem(409, "user_exists", "this address is already registered");
}

function userOut(user: IdentityUser): Record<string, unknown> {
  return {
    id: user.id,
    email: user.email,
    email_verified: user.emailVerified,
    created_at: user.createdAt.toISOString(),
    last_sign_in_at: user.lastSignInAt ? new Date(user.lastSignInAt).toISOString() : null,
  };
}

function isoString(value: Date | string): string {
  return new Date(value).toISOString();
}

/** A session as the engine sees it: never the session token. */
function sessionOut(session: IdentitySession): Record<string, unknown> {
  return {
    session_id: session.id,
    created_at: isoString(session.createdAt),
    refreshed_at: isoString(session.updatedAt),
    not_after: isoString(session.expiresAt),
    ip: session.ipAddress ?? null,
    user_agent: session.userAgent ?? null,
  };
}

/** The engine-facing admin API over one BetterAuth instance. */
export function internalHandler(deps: InternalDependencies) {
  const { auth, settings, mailer } = deps;

  async function findUser(id: string): Promise<IdentityUser | null> {
    if (!UUID_PATTERN.test(id)) return null;
    const ctx = await auth.$context;
    return await ctx.internalAdapter.findUserById(id);
  }

  /** Whether a user has the address already, or the id the caller chose. */
  async function taken(email: string, id: string | undefined): Promise<boolean> {
    const ctx = await auth.$context;
    if (await ctx.internalAdapter.findUserByEmail(email)) return true;
    return id !== undefined && (await findUser(id)) !== null;
  }

  /**
   * Create an identity user (and its password credential); null when the address
   * or the id is taken, including when a concurrent request won the race.
   * `id` is the caller's choice of user id; without one BetterAuth makes it.
   */
  async function createUser(
    email: string,
    password: string | undefined,
    emailVerified: boolean,
    id?: string,
  ): Promise<IdentityUser | null> {
    const ctx = await auth.$context;
    if (await taken(email, id)) return null;
    const hash = password === undefined ? undefined : await ctx.password.hash(password);
    let user: IdentityUser;
    try {
      user = await ctx.internalAdapter.createUser(
        {
          ...(id === undefined ? {} : { id }),
          email,
          name: email.split("@")[0] ?? email,
          emailVerified,
        },
        { method: "admin" },
      );
    } catch (error) {
      // A unique constraint lost a race: report it as taken.
      if (await taken(email, id)) return null;
      throw error;
    }
    if (hash !== undefined) {
      try {
        await ctx.internalAdapter.createAccount({
          userId: user.id,
          providerId: "credential",
          accountId: user.id,
          password: hash,
        });
      } catch (error) {
        await ctx.internalAdapter.deleteUser(user.id);
        throw error;
      }
    }
    return user;
  }

  /** A single-use invitation token (redeemed by `POST /auth/invitation/set-password`). */
  async function setPasswordToken(userId: string, seconds: number): Promise<string> {
    const ctx = await auth.$context;
    const token = generateId(24);
    await ctx.internalAdapter.createVerificationValue({
      value: userId,
      identifier: invitationIdentifier(token),
      expiresAt: new Date(Date.now() + seconds * 1000),
    });
    return token;
  }

  function config(): InternalResponse {
    return json(200, {
      signup_enabled: settings.signupEnabled,
      email_verification_required: settings.requireEmailVerification,
      mail_enabled: mailer !== null,
    });
  }

  /**
   * Create a user without mail. A caller that sends the `id` itself may repeat
   * the request when the answer got lost: a user with that id and address is
   * the one it created (200 instead of 201), not an address somebody else has.
   */
  async function provision(body: unknown): Promise<InternalResponse> {
    const email = emailField(body);
    const password = passwordField(body);
    if (email === null) return problem(422, "invalid_email", "email is missing or malformed");
    if (password === null) return passwordProblem();
    const id = field(body, "id");
    if (id !== undefined && !(typeof id === "string" && UUID_PATTERN.test(id))) {
      return problem(422, "invalid_id", "id must be a UUID");
    }
    const user = await createUser(email, password, field(body, "email_verified") === true, id);
    if (user !== null) return json(201, userOut(user));
    const earlier = id === undefined ? null : await findUser(id);
    if (earlier === null) return userExists();
    if (earlier.email !== email) return problem(409, "id_taken", "another user has this id");
    // The first request may still be between the user and its password.
    const ctx = await auth.$context;
    if (password !== undefined && !(await ctx.internalAdapter.findCredentialAccount(earlier.id))) {
      return problem(503, "user_pending", "the user is still being created, try again");
    }
    return json(200, userOut(earlier));
  }

  /**
   * Invite an address. A new address gets a passwordless identity user; an
   * existing user WITHOUT a password (invited before, link revoked or never
   * used) is treated the same way: a fresh single-use link replaces any old
   * one (200 instead of 201). A user who already has a password is
   * "registered" (409) and keeps the existing-account path. The password
   * check comes before the mailer check, so a missing relay never turns a
   * registered account into a new one.
   */
  async function invite(body: unknown): Promise<InternalResponse> {
    const email = emailField(body);
    if (email === null) return problem(422, "invalid_email", "email is missing or malformed");
    const ctx = await auth.$context;
    const found = (await ctx.internalAdapter.findUserByEmail(email)) as {
      user: IdentityUser;
    } | null;
    if (found !== null && (await ctx.internalAdapter.findCredentialAccount(found.user.id))) {
      return userExists();
    }
    // Nothing is created or re-minted without a mailer: the caller provisions instead.
    if (mailer === null)
      return problem(503, "mail_unavailable", new MailUnavailableError().message);
    const existing = found?.user ?? null;
    const user = existing ?? (await createUser(email, undefined, false));
    if (user === null) return userExists();
    try {
      if (existing !== null) await purgeInvitationTokens(ctx.adapter, existing.id);
      const token = await setPasswordToken(user.id, INVITATION_LINK_SECONDS);
      await mailer.send({
        to: email,
        ...templates.invitation(passwordLink(settings, "accept-invitation", token)),
      });
    } catch (error) {
      // A user created here is removed again, so a retry starts clean; an
      // existing passwordless user stays (with no live link).
      if (existing === null) await ctx.internalAdapter.deleteUser(user.id);
      console.warn("invitation failed", error instanceof Error ? error.message : error);
      return problem(503, "mail_failed", "the invitation email could not be sent");
    }
    return json(existing === null ? 201 : 200, userOut(user));
  }

  async function recover(id: string): Promise<InternalResponse> {
    const user = await findUser(id);
    if (user === null) return problem(404, "unknown_user", "unknown user");
    if (mailer === null)
      return problem(503, "mail_unavailable", new MailUnavailableError().message);
    await auth.api.requestPasswordReset({ body: { email: user.email } });
    return json(204);
  }

  async function update(id: string, body: unknown): Promise<InternalResponse> {
    const user = await findUser(id);
    if (user === null) return problem(404, "unknown_user", "unknown user");
    const ctx = await auth.$context;
    // Validate everything before the first write.
    const password = passwordField(body);
    if (password === null) return passwordProblem();
    const wantsEmail = field(body, "email") !== undefined;
    const email = wantsEmail ? emailField(body) : null;
    if (wantsEmail && email === null) return problem(422, "invalid_email", "email is malformed");
    if (email !== null) {
      const owner = (await ctx.internalAdapter.findUserByEmail(email)) as {
        user: IdentityUser;
      } | null;
      if (owner !== null && owner.user.id !== id) return userExists();
    }
    const hash = password === undefined ? undefined : await ctx.password.hash(password);
    if (email !== null) await ctx.internalAdapter.updateUser(id, { email, emailVerified: true });
    if (hash !== undefined) {
      if (await ctx.internalAdapter.findCredentialAccount(id)) {
        await ctx.internalAdapter.updatePassword(id, hash);
      } else {
        await ctx.internalAdapter.createAccount({
          userId: id,
          providerId: "credential",
          accountId: id,
          password: hash,
        });
      }
      // A password is set: no old invitation link may replace it.
      await purgeInvitationTokens(ctx.adapter, id);
    }
    return json(200, userOut((await findUser(id)) ?? user));
  }

  /**
   * Users by id (`{"ids": [...]}`, at most MAX_LOOKUP_IDS; ids that are not
   * UUIDs or not known are skipped) or by address (`{"email": "..."}`,
   * trimmed, case-insensitive). Exactly one of the two keys.
   */
  async function lookup(body: unknown): Promise<InternalResponse> {
    const ids = field(body, "ids");
    const email = field(body, "email");
    if ((ids === undefined) === (email === undefined)) {
      return problem(422, "invalid_lookup", "give exactly one of ids or email");
    }
    const ctx = await auth.$context;
    if (ids !== undefined) {
      if (!Array.isArray(ids)) return problem(422, "invalid_lookup", "ids must be an array");
      if (ids.length > MAX_LOOKUP_IDS) {
        return problem(422, "invalid_lookup", `at most ${MAX_LOOKUP_IDS} ids per lookup`);
      }
      const wanted = [
        ...new Set(
          ids.filter(
            (value): value is string => typeof value === "string" && UUID_PATTERN.test(value),
          ),
        ),
      ];
      if (wanted.length === 0) return json(200, { users: [] });
      const users = await ctx.adapter.findMany<IdentityUser>({
        model: "user",
        where: [{ field: "id", operator: "in", value: wanted }],
        limit: wanted.length,
      });
      return json(200, { users: users.map(userOut) });
    }
    if (typeof email !== "string") return problem(422, "invalid_lookup", "email must be a string");
    const address = email.trim();
    if (address === "") return json(200, { users: [] });
    const users = await ctx.adapter.findMany<IdentityUser>({
      model: "user",
      where: [{ field: "email", value: address, mode: "insensitive" }],
      limit: 1,
    });
    return json(200, { users: users.map(userOut) });
  }

  /** The user's active sessions (not yet expired), newest first; never the token. */
  async function listSessions(id: string): Promise<InternalResponse> {
    const user = await findUser(id);
    if (user === null) return problem(404, "unknown_user", "unknown user");
    const ctx = await auth.$context;
    const sessions = await ctx.adapter.findMany<IdentitySession>({
      model: "session",
      where: [
        { field: "userId", value: id },
        { field: "expiresAt", operator: "gt", value: new Date() },
      ],
      sortBy: { field: "createdAt", direction: "desc" },
      limit: MAX_LISTED_SESSIONS,
    });
    return json(200, { sessions: sessions.map(sessionOut) });
  }

  /** End the user's sessions; with `before`, only those that began earlier. */
  async function revokeSessions(id: string, body: unknown): Promise<InternalResponse> {
    const before = field(body, "before") ?? null;
    if (before !== null && (typeof before !== "string" || Number.isNaN(Date.parse(before)))) {
      return problem(422, "invalid_time", "before is not a point in time");
    }
    const user = await findUser(id);
    if (user === null) return problem(404, "unknown_user", "unknown user");
    const ctx = await auth.$context;
    const sessions = await ctx.internalAdapter.listSessions(id);
    if (before === null) {
      await ctx.internalAdapter.deleteUserSessions(id);
      return json(200, { revoked: sessions.length });
    }
    const limit = new Date(before);
    const older = sessions.filter((session) => session.createdAt < limit);
    if (older.length > 0) {
      await ctx.internalAdapter.deleteSessions(older.map((session) => session.token));
    }
    return json(200, { revoked: older.length });
  }

  /** The kernel revoked the invitation: its set-password link stops working. */
  async function revokeInvitation(id: string): Promise<InternalResponse> {
    const user = await findUser(id);
    if (user === null) return problem(404, "unknown_user", "unknown user");
    await purgeInvitationTokens((await auth.$context).adapter, id);
    return json(204);
  }

  async function remove(id: string): Promise<InternalResponse> {
    const user = await findUser(id);
    if (user !== null) await (await auth.$context).internalAdapter.deleteUser(id);
    return json(204);
  }

  return async function handle(request: InternalRequest): Promise<InternalResponse> {
    if (settings.internalSecret === "") {
      return problem(503, "internal_api_disabled", "AUTH_INTERNAL_SECRET is not configured");
    }
    if (!authorized(settings.internalSecret, request.authorization)) {
      return problem(401, "unauthorized", "missing or wrong internal secret");
    }
    const path = request.path.slice(INTERNAL_PREFIX.length);
    const segments = path.split("/").filter((segment) => segment !== "");
    const [resource, id, action] = segments;
    const method = request.method.toUpperCase();
    if (resource === "config" && segments.length === 1 && method === "GET") return config();
    if (resource === "invitations" && segments.length === 1 && method === "POST") {
      return invite(request.body);
    }
    if (resource === "users" && segments.length === 1 && method === "POST") {
      return provision(request.body);
    }
    if (resource === "users" && id === "lookup" && segments.length === 2 && method === "POST") {
      return lookup(request.body);
    }
    if (resource === "users" && id !== undefined && segments.length === 2) {
      if (method === "GET") {
        const user = await findUser(id);
        return user === null
          ? problem(404, "unknown_user", "unknown user")
          : json(200, userOut(user));
      }
      if (method === "PATCH") return update(id, request.body);
      if (method === "DELETE") return remove(id);
    }
    if (resource === "users" && id !== undefined && segments.length === 3 && method === "POST") {
      if (action === "recovery") return recover(id);
      if (action === "revoke-sessions") return revokeSessions(id, request.body);
    }
    if (
      resource === "users" &&
      id !== undefined &&
      segments.length === 3 &&
      action === "sessions" &&
      method === "GET"
    ) {
      return listSessions(id);
    }
    if (
      resource === "users" &&
      id !== undefined &&
      segments.length === 3 &&
      action === "invitation" &&
      method === "DELETE"
    ) {
      return revokeInvitation(id);
    }
    return problem(404, "not_found", "unknown internal endpoint");
  };
}
