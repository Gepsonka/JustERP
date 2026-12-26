/**
 * The BetterAuth instance: email and password sign-in, email verification,
 * password reset, and ES256 access tokens through the JWT plugin's JWKS
 * endpoint (`ARCHITECTURE.md` §15.1).
 *
 * Identity only: tenancy, roles, memberships and invitations stay in the
 * kernel, so the organization plugin is not used. The token payload comes
 * from the engine (`GET {ENGINE_INTERNAL_URL}/internal/v1/token-claims/{id}`:
 * tenant, principal type, roles or scopes, platform admin), the one place
 * claims are decided; a token is never minted without them.
 *
 * Later plugins (two-factor, passkey; issue #133) slot into `plugins`
 * below; their tables go into an identity-database migration
 * (`db/identity/migrations/`), and the schema-drift test keeps the two in step.
 */
import { betterAuth, type BetterAuthOptions } from "better-auth";
import { jwt } from "better-auth/plugins/jwt";
import type { AuthSettings } from "./config.ts";
import {
  INVITATION_SET_PASSWORD_PATH,
  invitationPlugin,
  purgeInvitationTokens,
} from "./invitation.ts";
import { MailUnavailableError, templates, type Mailer } from "./mailer.ts";
import { MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH } from "./passwords.ts";
import { fetchWithRetry, type RetryLimits } from "./retry.ts";
import {
  accountFields,
  jwksFields,
  rateLimitFields,
  sessionFields,
  userAdditionalFields,
  userFields,
  verificationFields,
} from "./schema.ts";

/** Access-token lifetime (the engine checks membership on every request). */
export const ACCESS_TOKEN_LIFETIME = "1h";

/** Invitation links stay valid as long as the invitation itself (7 days). */
export const INVITATION_LINK_SECONDS = 7 * 24 * 60 * 60;

/** Recovery links expire after an hour. */
export const RECOVERY_LINK_SECONDS = 60 * 60;

/** Window (seconds) of the sign-in rate limit (`AUTH_SIGN_IN_RATE_LIMIT` attempts each). */
export const SIGN_IN_RATE_LIMIT_WINDOW = 60;

/** Resolves the kernel claims for one identity user. */
export type ClaimsResolver = (userId: string) => Promise<Record<string, unknown>>;

/** How long one question to the engine may take, and a token request in all. */
export const CLAIMS_LIMITS: RetryLimits = { attemptMs: 5000, totalMs: 12_000, pauseMs: 250 };

/** The engine refused or failed to resolve the claims: no token is minted. */
export class ClaimsUnavailableError extends Error {
  constructor(detail: string) {
    super(`token claims unavailable: ${detail}`);
    this.name = "ClaimsUnavailableError";
  }
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

/** The keys each principal type's claims carry (`erp_core.kernel.claims`). */
const CLAIM_KEYS = {
  user: { required: ["principal_type", "roles", "platform_admin"], list: "roles" },
  service: {
    required: ["tenant_id", "principal_type", "scopes", "platform_admin"],
    list: "scopes",
  },
} as const;

/**
 * The engine's claims, checked against the exact shape it builds: a UUID
 * `tenant_id` or none (a person without a membership), `principal_type`
 * `user` with string `roles` or `service` with string `scopes`, a boolean
 * `platform_admin`, and no other key. Anything else throws, so a process
 * that is not the engine cannot get its own claims signed.
 */
export function parseClaims(body: unknown): Record<string, unknown> {
  if (typeof body !== "object" || body === null || Array.isArray(body)) {
    throw new ClaimsUnavailableError("engine answered with a body that is not an object");
  }
  const claims = body as Record<string, unknown>;
  const type = claims.principal_type;
  if (type !== "user" && type !== "service") {
    throw new ClaimsUnavailableError("engine answered without a known principal_type");
  }
  const shape = CLAIM_KEYS[type];
  const allowed = new Set<string>([...shape.required, "tenant_id"]);
  const extra = Object.keys(claims).filter((key) => !allowed.has(key));
  if (extra.length > 0) {
    throw new ClaimsUnavailableError(`engine answered with unexpected claims: ${extra.join(", ")}`);
  }
  const missing = shape.required.filter((key) => !(key in claims));
  if (missing.length > 0) {
    throw new ClaimsUnavailableError(`engine answered without ${missing.join(", ")}`);
  }
  if (
    "tenant_id" in claims &&
    (typeof claims.tenant_id !== "string" || !UUID_PATTERN.test(claims.tenant_id))
  ) {
    throw new ClaimsUnavailableError("engine answered with a tenant_id that is not a UUID");
  }
  if (!isStringArray(claims[shape.list])) {
    throw new ClaimsUnavailableError(`engine answered with ${shape.list} that are not strings`);
  }
  if (typeof claims.platform_admin !== "boolean") {
    throw new ClaimsUnavailableError("engine answered with a platform_admin that is not a boolean");
  }
  return claims;
}

/**
 * The kernel claims from the engine's internal API, authenticated with the
 * shared `AUTH_INTERNAL_SECRET`. Anything but a 200 with the exact claims
 * shape (a refusal, an engine error, an unreachable engine, a malformed or
 * unexpected body; see `parseClaims`) throws, so the token request fails
 * instead of minting a token without claims or with claims the engine did
 * not build. An engine that does not answer is asked again within `limits`.
 */
export function engineClaims(
  url: string,
  secret: string,
  fetchImpl: typeof fetch = fetch,
  limits: RetryLimits = CLAIMS_LIMITS,
): ClaimsResolver {
  const base = url.replace(/\/+$/, "");
  return async (userId) => {
    let response: Response;
    try {
      response = await fetchWithRetry(
        fetchImpl,
        `${base}/internal/v1/token-claims/${encodeURIComponent(userId)}`,
        {
          method: "GET",
          headers: { Authorization: `Bearer ${secret}`, Accept: "application/json" },
        },
        limits,
      );
    } catch (error) {
      throw new ClaimsUnavailableError(
        `engine unreachable (${error instanceof Error ? error.message : String(error)})`,
      );
    }
    if (response.status !== 200) {
      throw new ClaimsUnavailableError(`engine answered ${response.status}`);
    }
    let body: unknown;
    try {
      body = await response.json();
    } catch {
      throw new ClaimsUnavailableError("engine answered with a body that is not JSON");
    }
    return parseClaims(body);
  };
}

export interface AuthDependencies {
  /** The identity database BetterAuth reads and writes: a pool with `identity` on the search path. */
  database: BetterAuthOptions["database"];
  claims: ClaimsResolver;
  mailer: Mailer | null;
  /** Called after a password reset; `createAuth` marks the address verified. */
  onPasswordReset?: (userId: string) => Promise<void>;
  /** Called whenever a user gets a password; `createAuth` drops their invitation tokens. */
  onPasswordSet?: (userId: string) => Promise<void>;
}

/** The user id of a credential account record that carries a password, else null. */
function passwordOwner(record: unknown): string | null {
  if (typeof record !== "object" || record === null) return null;
  const { providerId, userId, password } = record as Record<string, unknown>;
  if (providerId !== undefined && providerId !== "credential") return null;
  return typeof userId === "string" && typeof password === "string" && password !== ""
    ? userId
    : null;
}

async function deliver(
  mailer: Mailer | null,
  to: string,
  message: { subject: string; text: string },
): Promise<void> {
  if (mailer === null) throw new MailUnavailableError();
  await mailer.send({ to, ...message });
}

/** Where a set-password link lands in the web app. */
export function passwordLink(settings: AuthSettings, page: string, token: string): string {
  return `${settings.webUrl}/${page}?token=${encodeURIComponent(token)}`;
}

/**
 * The BetterAuth options for these settings. Exported on its own so the
 * schema-drift test can read the expected tables without a database.
 */
export function authOptions(
  settings: AuthSettings,
  deps: Partial<AuthDependencies> = {},
): BetterAuthOptions {
  const mailer = deps.mailer ?? null;
  const claims = deps.claims;
  return {
    appName: "JustERP",
    baseURL: settings.publicUrl,
    basePath: settings.basePath,
    secret: settings.secret,
    trustedOrigins: settings.trustedOrigins,
    // typescript-eslint cannot resolve BetterAuth's database option type
    // (tsc can); the value is passed through unchanged.
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    ...(deps.database === undefined ? {} : { database: deps.database }),
    telemetry: { enabled: false },
    advanced: {
      database: { generateId: "uuid" },
      // The server pins X-Forwarded-For to the socket peer unless that peer
      // is a trusted proxy (server.ts); BetterAuth walks the chain past the
      // same trusted hops to the real client.
      ipAddress: { ipAddressHeaders: ["x-forwarded-for"], trustedProxies: settings.trustedProxies },
    },
    user: {
      fields: userFields,
      additionalFields: userAdditionalFields,
      // Two steps, like a secure email change: the current address confirms
      // first (and so learns about the change), then the new address is
      // verified, and only then does the email change.
      changeEmail: {
        enabled: true,
        ...(mailer === null
          ? {}
          : {
              sendChangeEmailConfirmation: async ({ user, newEmail, url }) =>
                deliver(mailer, user.email, templates.changeEmailConfirmation(newEmail, url)),
            }),
      },
    },
    session: { fields: sessionFields },
    account: { fields: accountFields },
    verification: { fields: verificationFields },
    rateLimit: {
      enabled: true,
      storage: "database",
      modelName: "rate_limit",
      fields: rateLimitFields,
      customRules: {
        "/sign-in/email": { window: SIGN_IN_RATE_LIMIT_WINDOW, max: settings.signInRateLimit },
        [INVITATION_SET_PASSWORD_PATH]: {
          window: SIGN_IN_RATE_LIMIT_WINDOW,
          max: settings.signInRateLimit,
        },
      },
    },
    emailAndPassword: {
      enabled: true,
      minPasswordLength: MIN_PASSWORD_LENGTH,
      maxPasswordLength: MAX_PASSWORD_LENGTH,
      disableSignUp: !settings.signupEnabled,
      requireEmailVerification: settings.requireEmailVerification,
      resetPasswordTokenExpiresIn: RECOVERY_LINK_SECONDS,
      revokeSessionsOnPasswordReset: true,
      sendResetPassword: async ({ user, token }) =>
        deliver(
          mailer,
          user.email,
          templates.recovery(passwordLink(settings, "reset-password", token)),
        ),
      // A reset link reached the inbox, so the holder owns the address.
      onPasswordReset: async ({ user }) => {
        await deps.onPasswordSet?.(user.id);
        if (!user.emailVerified) await deps.onPasswordReset?.(user.id);
      },
    },
    emailVerification: {
      ...(mailer === null
        ? {}
        : {
            sendVerificationEmail: async ({ user, url }) =>
              deliver(mailer, user.email, templates.verification(url)),
          }),
      autoSignInAfterVerification: false,
    },
    databaseHooks: {
      // A password set through any path (change, credential creation) ends
      // every unused invitation link of the user.
      account: {
        create: {
          after: async (account) => {
            const owner = passwordOwner(account);
            if (owner !== null) await deps.onPasswordSet?.(owner);
          },
        },
        update: {
          after: async (account) => {
            const owner = passwordOwner(account);
            if (owner !== null) await deps.onPasswordSet?.(owner);
          },
        },
      },
      session: {
        create: {
          // The user directory shows the last sign-in.
          after: async (session, context) => {
            await context?.context.internalAdapter.updateUser(session.userId, {
              lastSignInAt: new Date(),
            });
          },
        },
      },
    },
    plugins: [
      invitationPlugin(),
      jwt({
        jwks: { keyPairConfig: { alg: "ES256" } },
        jwt: {
          issuer: settings.jwtIssuer,
          audience: settings.jwtAudience,
          expirationTime: ACCESS_TOKEN_LIFETIME,
          definePayload: async ({ user }) => ({
            email: user.email,
            ...(claims === undefined ? {} : await claims(user.id)),
          }),
        },
        schema: { jwks: { fields: jwksFields } },
      }),
    ],
  };
}

/** Build the live BetterAuth instance. */
export function createAuth(settings: AuthSettings, deps: AuthDependencies) {
  const auth = betterAuth(
    authOptions(settings, {
      ...deps,
      onPasswordSet: async (userId) => {
        await purgeInvitationTokens((await auth.$context).adapter, userId);
      },
      onPasswordReset: async (userId) => {
        const context = await auth.$context;
        await context.internalAdapter.updateUser(userId, { emailVerified: true });
      },
    }),
  );
  return auth;
}

export type Auth = ReturnType<typeof createAuth>;
