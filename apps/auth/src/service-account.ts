/**
 * Sign-in for service accounts (ADR 0014): a secret for a short-lived token.
 *
 * `POST /auth/service-account/token` takes `client_id` (the account) and
 * `client_secret`, as JSON or as a form, and answers with an access token.
 * The engine decides: it gets the hash of the secret and answers with the
 * subject and the claims, or not at all. Every refusal is the same 401, so the
 * answer never tells whether the account exists, is disabled or has another
 * secret.
 *
 * Refused attempts count per client address, tokens per account. So programs
 * behind one address don't use up each other's limit, and one with a wrong
 * secret can still be stopped, as nobody knows yet whose it is.
 */
import { createHash } from "node:crypto";
import type { BetterAuthPlugin } from "better-auth";
import { APIError, createAuthEndpoint, getIP } from "better-auth/api";
import { signJWT, type JwtOptions } from "better-auth/plugins/jwt";
import { AttemptLimit, type AttemptRule } from "./attempt-limit.ts";

/** Path of the public endpoint (under the BetterAuth base path). */
export const SERVICE_ACCOUNT_TOKEN_PATH = "/service-account/token";

/** Lifetime of a service account's token; the engine checks the account on every request. */
export const SERVICE_TOKEN_SECONDS = 15 * 60;

/** Longer than any secret the engine issues; longer input is not worth hashing. */
const MAX_FIELD_LENGTH = 200;

/** Whose token it is and what it says. */
export interface ServiceIdentity {
  subject: string;
  claims: Record<string, unknown>;
}

/** The identity behind an account id and the SHA-256 of a secret, or null. */
export type ServiceAccountResolver = (
  accountId: string,
  secretHash: string,
) => Promise<ServiceIdentity | null>;

/** The stored form of a secret (`erp_core.kernel.account_admin.hash_secret`). */
export function hashSecret(secret: string): string {
  return createHash("sha256").update(secret, "utf8").digest("hex");
}

function credential(body: unknown, name: string): string | null {
  if (typeof body !== "object" || body === null) return null;
  const value = (body as Record<string, unknown>)[name];
  return typeof value === "string" && value !== "" && value.length <= MAX_FIELD_LENGTH
    ? value
    : null;
}

function invalidClient(): APIError {
  return new APIError("UNAUTHORIZED", {
    code: "invalid_client",
    error: "invalid_client",
    message: "Unknown client or wrong secret",
  });
}

function tooMany(seconds: number): APIError {
  return new APIError(
    "TOO_MANY_REQUESTS",
    { message: "Too many requests. Please try again later." },
    { "X-Retry-After": String(seconds) },
  );
}

/** The BetterAuth plugin serving the token endpoint. */
export function serviceAccountPlugin(
  resolve: ServiceAccountResolver,
  jwtOptions: JwtOptions,
  rule: AttemptRule,
): BetterAuthPlugin {
  return {
    id: "justerp-service-account",
    endpoints: {
      serviceAccountToken: createAuthEndpoint(
        SERVICE_ACCOUNT_TOKEN_PATH,
        {
          method: "POST",
          metadata: {
            allowedMediaTypes: ["application/json", "application/x-www-form-urlencoded"],
          },
        },
        async (ctx) => {
          const limit = new AttemptLimit(ctx.context.adapter, rule);
          const headers = ctx.request ?? ctx.headers ?? new Headers();
          const address = `${SERVICE_ACCOUNT_TOKEN_PATH}|address|${getIP(headers, ctx.context.options) ?? "unknown"}`;
          const blocked = await limit.wait(address);
          if (blocked !== null) throw tooMany(blocked);
          const refuse = async (): Promise<APIError> => {
            const wait = await limit.count(address);
            return wait === null ? invalidClient() : tooMany(wait);
          };

          const clientId = credential(ctx.body, "client_id");
          const clientSecret = credential(ctx.body, "client_secret");
          if (clientId === null || clientSecret === null) throw await refuse();
          let identity: ServiceIdentity | null;
          try {
            identity = await resolve(clientId, hashSecret(clientSecret));
          } catch (error) {
            ctx.context.logger.error(
              `service account sign-in failed: ${error instanceof Error ? error.message : "error"}`,
            );
            throw new APIError("SERVICE_UNAVAILABLE", {
              code: "temporarily_unavailable",
              error: "temporarily_unavailable",
              message: "Sign-in is not available right now",
            });
          }
          if (identity === null) throw await refuse();
          const wait = await limit.count(
            `${SERVICE_ACCOUNT_TOKEN_PATH}|account|${identity.subject}`,
          );
          if (wait !== null) throw tooMany(wait);
          const now = Math.floor(Date.now() / 1000);
          const token = await signJWT(ctx, {
            options: jwtOptions,
            payload: {
              ...identity.claims,
              sub: identity.subject,
              iat: now,
              exp: now + SERVICE_TOKEN_SECONDS,
            },
          });
          ctx.setHeader("cache-control", "no-store");
          return ctx.json({
            access_token: token,
            token_type: "Bearer",
            expires_in: SERVICE_TOKEN_SECONDS,
          });
        },
      ),
    },
  };
}
