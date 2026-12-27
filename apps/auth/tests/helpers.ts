/** Shared fixtures: settings and an in-memory BetterAuth for the sidecar tests. */
import { memoryAdapter } from "better-auth/adapters/memory";
import { createAuth, type ClaimsResolver } from "../src/auth.ts";
import { loadSettings, type AuthSettings } from "../src/config.ts";
import type { MailMessage, Mailer } from "../src/mailer.ts";
import type { ServiceAccountResolver } from "../src/service-account.ts";

export const INTERNAL_SECRET = "test-internal-secret-0123456789";
export const PUBLIC_URL = "http://127.0.0.1:7527";
export const WEB_URL = "http://127.0.0.1:5527";
export const ENGINE_URL = "http://127.0.0.1:8527";

export function testSettings(overrides: Record<string, string> = {}): AuthSettings {
  return loadSettings({
    AUTH_PUBLIC_URL: PUBLIC_URL,
    AUTH_WEB_URL: WEB_URL,
    AUTH_DATABASE_URL: "postgresql://erp_auth@localhost/unused",
    AUTH_SECRET: "test-secret-0123456789-0123456789-0123456789",
    AUTH_INTERNAL_SECRET: INTERNAL_SECRET,
    ENGINE_INTERNAL_URL: ENGINE_URL,
    JWT_ISS: `${PUBLIC_URL}/auth`,
    JWT_AUD: "authenticated",
    ...overrides,
  });
}

/** Records mail instead of sending it. */
export class RecordingMailer implements Mailer {
  readonly sent: MailMessage[] = [];

  async send(message: MailMessage): Promise<void> {
    this.sent.push(message);
  }

  /** The `token` query parameter of the link in the last mail. */
  lastToken(): string {
    const text = this.sent.at(-1)?.text ?? "";
    const url = /https?:\/\/\S+/.exec(text)?.[0];
    if (url === undefined) throw new Error("no link in the last mail");
    const token = new URL(url).searchParams.get("token");
    if (token === null) throw new Error("no token in the last link");
    return token;
  }
}

export interface TestAuth {
  auth: ReturnType<typeof createAuth>;
  settings: AuthSettings;
  mailer: RecordingMailer | null;
}

/** A real BetterAuth instance over the in-memory adapter. */
export function memoryAuth(
  options: {
    mail?: boolean;
    claims?: ClaimsResolver;
    serviceAccounts?: ServiceAccountResolver;
    settings?: AuthSettings;
  } = {},
): TestAuth {
  const settings = options.settings ?? testSettings();
  const mailer = options.mail === false ? null : new RecordingMailer();
  const database = memoryAdapter({
    user: [],
    session: [],
    account: [],
    verification: [],
    jwks: [],
    rate_limit: [],
  });
  const auth = createAuth(settings, {
    database,
    claims: options.claims ?? (async () => ({})),
    ...(options.serviceAccounts === undefined ? {} : { serviceAccounts: options.serviceAccounts }),
    mailer,
  });
  return { auth, settings, mailer };
}

/** Call a public BetterAuth endpoint the way a browser on the web origin does. */
export async function publicCall(
  auth: ReturnType<typeof createAuth>,
  path: string,
  init: { method?: string; body?: unknown; cookie?: string; origin?: string } = {},
): Promise<Response> {
  const headers = new Headers({
    origin: init.origin ?? WEB_URL,
    "content-type": "application/json",
  });
  if (init.cookie !== undefined) headers.set("cookie", init.cookie);
  return auth.handler(
    new Request(`${PUBLIC_URL}/auth${path}`, {
      method: init.method ?? (init.body === undefined ? "GET" : "POST"),
      headers,
      ...(init.body === undefined ? {} : { body: JSON.stringify(init.body) }),
    }),
  );
}

/** The cookie header a browser would send back after `response`. */
export function cookieFrom(response: Response): string {
  return response.headers
    .getSetCookie()
    .map((cookie) => cookie.split(";")[0])
    .join("; ");
}
