/**
 * Sidecar settings, read once from the environment (`.env.example`).
 *
 * Every value that changes between deployments comes from here; nothing
 * else in the sidecar reads `process.env`. Missing required values fail
 * at start-up with the variable name, never later inside a request.
 */

export interface SmtpSettings {
  host: string;
  port: number;
  username: string;
  password: string;
  useStartTls: boolean;
  fromAddress: string;
  timeoutSeconds: number;
}

export interface AuthSettings {
  /** Public listener (`/auth`, `/health`): port and bind address. */
  port: number;
  host: string;
  /** Internal listener (`/internal/v1`, engine only): port and bind address. */
  internalPort: number;
  internalHost: string;
  /** Proxy addresses (exact or IPv4 CIDR) whose X-Forwarded-For is believed. */
  trustedProxies: string[];
  /**
   * Postgres URL of the identity database (`<main>_identity`, e.g.
   * `justerp_identity`) for the `erp_auth` role. The sidecar connects to
   * nothing else: kernel data (claims) comes from the engine's internal API.
   */
  databaseUrl: string;
  /** Secret BetterAuth signs cookies and encrypts the JWKS private keys with. */
  secret: string;
  /** Public URL of the auth endpoints as the browser reaches them (cookies, links). */
  publicUrl: string;
  /** Path prefix of the public BetterAuth endpoints. */
  basePath: string;
  /** Web app URL: invitation and recovery links land there. */
  webUrl: string;
  /** Browser origins allowed to call the public endpoints. */
  trustedOrigins: string[];
  /**
   * Shared secret for the engine-only `/internal/v1` endpoints (both ways:
   * the engine calls the sidecar's, the sidecar calls the engine's token
   * claims); empty refuses them.
   */
  internalSecret: string;
  /** Base URL of the engine's internal API (token claims for every access token). */
  engineInternalUrl: string;
  /** JWT `iss` and `aud` (must match the engine's `JWT_ISS` / `JWT_AUD`). */
  jwtIssuer: string;
  jwtAudience: string;
  /** Public self-registration (off by default: users are invited). */
  signupEnabled: boolean;
  /** Password sign-in only after the address is proven (on by default). */
  requireEmailVerification: boolean;
  /** Password sign-in attempts per client address and minute. */
  signInRateLimit: number;
  /** Tokens per service account, and refused requests per client address, per minute. */
  serviceTokenRateLimit: number;
  /** SMTP relay for invitation, verification and recovery mail; null disables mail. */
  smtp: SmtpSettings | null;
}

export const DEFAULT_PORT = 8001;
export const DEFAULT_INTERNAL_PORT = 8002;
/** Both listeners bind to loopback unless configured otherwise (containers set 0.0.0.0). */
export const DEFAULT_HOST = "127.0.0.1";
export const DEFAULT_BASE_PATH = "/auth";
export const DEFAULT_SIGN_IN_RATE_LIMIT = 10;
/** A program needs one token in 15 minutes; the rest is for restarts and mistakes. */
export const DEFAULT_SERVICE_TOKEN_RATE_LIMIT = 30;
/** The engine API's internal listener in local development (`ENGINE_INTERNAL_PORT`). */
export const DEFAULT_ENGINE_INTERNAL_URL = "http://127.0.0.1:8003";

type Env = Record<string, string | undefined>;

function required(env: Env, name: string): string {
  const value = env[name]?.trim() ?? "";
  if (value === "") throw new Error(`${name} is not configured`);
  return value;
}

function flag(env: Env, name: string, fallback: boolean): boolean {
  const raw = env[name]?.trim().toLowerCase() ?? "";
  if (raw === "") return fallback;
  if (["1", "true", "yes", "on"].includes(raw)) return true;
  if (["0", "false", "no", "off"].includes(raw)) return false;
  throw new Error(`${name} must be true or false, got ${JSON.stringify(env[name])}`);
}

function integer(env: Env, name: string, fallback: number): number {
  const raw = env[name]?.trim() ?? "";
  if (raw === "") return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value <= 0) throw new Error(`${name} must be a positive integer`);
  return value;
}

function positiveNumber(env: Env, name: string, fallback: number): number {
  const raw = env[name]?.trim() ?? "";
  if (raw === "") return fallback;
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) throw new Error(`${name} must be a positive number`);
  return value;
}

function list(env: Env, name: string): string[] {
  return (env[name] ?? "")
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item !== "");
}

/** The trimmed value, or the fallback when unset or blank. */
function optional(env: Env, name: string, fallback: string): string {
  const value = env[name]?.trim() ?? "";
  return value === "" ? fallback : value;
}

function smtpSettings(env: Env): SmtpSettings | null {
  const host = env.JUSTERP_SMTP_HOST?.trim() ?? "";
  if (host === "") return null;
  return {
    host,
    port: integer(env, "JUSTERP_SMTP_PORT", 587),
    username: env.JUSTERP_SMTP_USERNAME?.trim() ?? "",
    password: env.JUSTERP_SMTP_PASSWORD ?? "",
    useStartTls: flag(env, "JUSTERP_SMTP_USE_STARTTLS", true),
    fromAddress: optional(env, "JUSTERP_SMTP_FROM_ADDRESS", "justerp@localhost"),
    timeoutSeconds: positiveNumber(env, "JUSTERP_SMTP_TIMEOUT_SECONDS", 15),
  };
}

/**
 * The names of the variables that still have a secret of `.env.example`, which
 * is public. The same marks as in `erp_core/example_secrets.py`.
 */
export function exampleSecrets(env: Env): string[] {
  const example = /local-dev-only|:\/\/[^:/@]+:postgres@/;
  return Object.keys(env)
    .filter((name) => example.test(env[name] ?? ""))
    .sort();
}

function trimSlash(url: string): string {
  return url.replace(/\/+$/, "");
}

/**
 * `ENGINE_INTERNAL_URL` as an http(s) base URL without a trailing slash.
 * Required once the internal secret is set (tokens carry claims from it);
 * without the secret no token can get claims anyway, so local dev falls
 * back to the default engine address.
 */
function engineInternalUrl(env: Env, internalSecret: string): string {
  const raw =
    internalSecret === ""
      ? optional(env, "ENGINE_INTERNAL_URL", DEFAULT_ENGINE_INTERNAL_URL)
      : required(env, "ENGINE_INTERNAL_URL");
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error("ENGINE_INTERNAL_URL must be an http(s) URL");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("ENGINE_INTERNAL_URL must be an http(s) URL");
  }
  return trimSlash(raw);
}

/** Parse the sidecar settings; throws with the variable name when one is missing. */
export function loadSettings(env: Env = process.env): AuthSettings {
  const publicUrl = trimSlash(required(env, "AUTH_PUBLIC_URL"));
  const webUrl = trimSlash(optional(env, "AUTH_WEB_URL", publicUrl));
  const origins = list(env, "AUTH_TRUSTED_ORIGINS").map(trimSlash);
  const port = integer(env, "AUTH_PORT", DEFAULT_PORT);
  const internalPort = integer(env, "AUTH_INTERNAL_PORT", DEFAULT_INTERNAL_PORT);
  if (internalPort === port) throw new Error("AUTH_INTERNAL_PORT must differ from AUTH_PORT");
  const internalSecret = env.AUTH_INTERNAL_SECRET ?? "";
  return {
    port,
    host: optional(env, "AUTH_HOST", DEFAULT_HOST),
    internalPort,
    internalHost: optional(env, "AUTH_INTERNAL_HOST", DEFAULT_HOST),
    trustedProxies: list(env, "AUTH_TRUSTED_PROXIES"),
    databaseUrl: required(env, "AUTH_DATABASE_URL"),
    secret: required(env, "AUTH_SECRET"),
    publicUrl,
    basePath: DEFAULT_BASE_PATH,
    webUrl,
    trustedOrigins: [...new Set([new URL(webUrl).origin, ...origins])],
    internalSecret,
    engineInternalUrl: engineInternalUrl(env, internalSecret),
    jwtIssuer: required(env, "JWT_ISS"),
    jwtAudience: required(env, "JWT_AUD"),
    signupEnabled: flag(env, "AUTH_SIGNUP_ENABLED", false),
    requireEmailVerification: flag(env, "AUTH_REQUIRE_EMAIL_VERIFICATION", true),
    signInRateLimit: integer(env, "AUTH_SIGN_IN_RATE_LIMIT", DEFAULT_SIGN_IN_RATE_LIMIT),
    serviceTokenRateLimit: integer(
      env,
      "AUTH_SERVICE_TOKEN_RATE_LIMIT",
      DEFAULT_SERVICE_TOKEN_RATE_LIMIT,
    ),
    smtp: smtpSettings(env),
  };
}
