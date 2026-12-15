import type { Page, Route } from "@playwright/test";

/**
 * Hermetic auth sidecar (BetterAuth) for the e2e specs: the public
 * endpoints the web client calls under `/auth`, for one account. The
 * session is signed out until the login form posts the right password;
 * after that `get-session` and `token` answer, across page loads.
 */
export const E2E_USER = { id: "user-1", email: "test@example.com" };

export interface StubAuthOptions {
  /** Only this password signs in; any password works when omitted. */
  password?: string;
  /** `tenant_id` claim of issued tokens (any non-empty value signs in the shell). */
  tenantId?: string;
  /** Start signed in (no login form needed). */
  signedIn?: boolean;
  /**
   * Invitation token `POST /auth/invitation/set-password` accepts once
   * (signing the account in); each accepted request body is pushed to
   * `invitationBodies`.
   */
  invitationToken?: string;
  invitationBodies?: unknown[];
}

function base64Url(value: string): string {
  return Buffer.from(value).toString("base64url");
}

/** An unsigned JWT-shaped access token (the app only decodes it). */
export function e2eToken(tenantId: string): string {
  const header = base64Url(JSON.stringify({ alg: "ES256", kid: "e2e" }));
  const payload = base64Url(
    JSON.stringify({
      sub: E2E_USER.id,
      email: E2E_USER.email,
      tenant_id: tenantId,
      exp: Math.floor(Date.now() / 1000) + 3600,
    }),
  );
  return `${header}.${payload}.e2e`;
}

function json(route: Route, status: number, body: unknown): Promise<void> {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const USER = {
  ...E2E_USER,
  name: "Test",
  emailVerified: true,
  createdAt: "2026-01-01T00:00:00.000Z",
  updatedAt: "2026-01-01T00:00:00.000Z",
};

export async function stubAuth(page: Page, options: StubAuthOptions = {}): Promise<void> {
  let signedIn = options.signedIn ?? false;
  const token = e2eToken(options.tenantId ?? "tenant-1");
  await page.route("**/auth/get-session**", (route) =>
    json(
      route,
      200,
      signedIn
        ? {
            session: {
              id: "e2e-session",
              userId: E2E_USER.id,
              token: "e2e-session",
              expiresAt: "2099-01-01T00:00:00.000Z",
              createdAt: "2026-01-01T00:00:00.000Z",
              updatedAt: "2026-01-01T00:00:00.000Z",
            },
            user: USER,
          }
        : null,
    ),
  );
  await page.route("**/auth/sign-in/email**", (route) => {
    const posted = route.request().postDataJSON() as { password?: string } | null;
    if (options.password !== undefined && posted?.password !== options.password) {
      return json(route, 401, {
        code: "INVALID_EMAIL_OR_PASSWORD",
        message: "Invalid email or password",
      });
    }
    signedIn = true;
    return json(route, 200, { redirect: false, token: "e2e-session", user: USER });
  });
  await page.route("**/auth/token**", (route) =>
    signedIn ? json(route, 200, { token }) : json(route, 401, { message: "Unauthorized" }),
  );
  await page.route("**/auth/invitation/set-password**", (route) => {
    const posted = route.request().postDataJSON() as { token?: string } | null;
    if (options.invitationToken === undefined || posted?.token !== options.invitationToken) {
      return json(route, 400, { code: "INVALID_TOKEN", message: "Invalid token" });
    }
    options.invitationBodies?.push(posted);
    signedIn = true;
    return json(route, 200, { user: { id: E2E_USER.id, email: E2E_USER.email } });
  });
  await page.route("**/auth/sign-out**", (route) => {
    signedIn = false;
    return json(route, 200, { success: true });
  });
}
