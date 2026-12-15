import { http, HttpResponse, type HttpHandler } from "msw";

/**
 * In-memory auth sidecar for unit tests: the public BetterAuth endpoints
 * the web client calls (`/auth/*`), backed by one account. Tests read
 * `calls` to assert what the app sent; the access token is a JWT-shaped
 * string whose payload carries the claims (the app only decodes it).
 */
export interface FakeAccount {
  id: string;
  email: string;
  password: string;
  /** `tenant_id` claim of issued tokens; null for a user without membership. */
  tenantId: string | null;
}

export interface FakeAuthCall {
  path: string;
  body: Record<string, unknown> | null;
}

function base64Url(value: string): string {
  return btoa(value).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** A JWT-shaped token with the given claims (unsigned: tests only). */
export function fakeJwt(claims: Record<string, unknown>): string {
  const header = base64Url(JSON.stringify({ alg: "ES256", kid: "test" }));
  const payload = base64Url(
    JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600, ...claims }),
  );
  return `${header}.${payload}.signature`;
}

export class FakeAuthSidecar {
  account: FakeAccount;
  signedIn: boolean;
  /** Valid set-password tokens (invitation or recovery links). */
  resetTokens = new Set<string>();
  /** Valid invitation tokens (each signs the account in once). */
  invitationTokens = new Set<string>();
  calls: FakeAuthCall[] = [];
  /** Counts tokens issued, so tests can tell refreshes apart. */
  issued = 0;

  constructor(options: { signedIn?: boolean; account?: Partial<FakeAccount> } = {}) {
    this.signedIn = options.signedIn ?? false;
    this.account = {
      id: "user-1",
      email: "test@example.com",
      password: "secret",
      tenantId: "tenant-1",
      ...options.account,
    };
  }

  callsTo(path: string): FakeAuthCall[] {
    return this.calls.filter((call) => call.path === path);
  }

  private user(): Record<string, unknown> {
    return {
      id: this.account.id,
      email: this.account.email,
      name: this.account.email,
      emailVerified: true,
      createdAt: "2026-01-01T00:00:00.000Z",
      updatedAt: "2026-01-01T00:00:00.000Z",
    };
  }

  private session(): Record<string, unknown> {
    return {
      session: {
        id: "session-1",
        userId: this.account.id,
        token: "session-token",
        expiresAt: "2099-01-01T00:00:00.000Z",
        createdAt: "2026-01-01T00:00:00.000Z",
        updatedAt: "2026-01-01T00:00:00.000Z",
      },
      user: this.user(),
    };
  }

  private async record(path: string, request: Request): Promise<Record<string, unknown> | null> {
    const body =
      request.method === "GET"
        ? null
        : ((await request.json().catch(() => null)) as Record<string, unknown> | null);
    this.calls.push({ path, body });
    return body;
  }

  private unauthorized(): Response {
    return HttpResponse.json({ code: "UNAUTHORIZED", message: "Unauthorized" }, { status: 401 });
  }

  handlers(): HttpHandler[] {
    return [
      http.get("*/auth/get-session", async ({ request }) => {
        await this.record("get-session", request);
        return HttpResponse.json(this.signedIn ? this.session() : null);
      }),
      http.post("*/auth/sign-in/email", async ({ request }) => {
        const body = await this.record("sign-in", request);
        if (body?.email !== this.account.email || body.password !== this.account.password) {
          return HttpResponse.json(
            { code: "INVALID_EMAIL_OR_PASSWORD", message: "Invalid email or password" },
            { status: 401 },
          );
        }
        this.signedIn = true;
        return HttpResponse.json({ redirect: false, token: "session-token", user: this.user() });
      }),
      http.post("*/auth/sign-out", async ({ request }) => {
        await this.record("sign-out", request);
        this.signedIn = false;
        return HttpResponse.json({ success: true });
      }),
      http.get("*/auth/token", async ({ request }) => {
        await this.record("token", request);
        if (!this.signedIn) return this.unauthorized();
        this.issued += 1;
        const claims: Record<string, unknown> = {
          sub: this.account.id,
          email: this.account.email,
          principal_type: "user",
          roles: [],
          iteration: this.issued,
        };
        if (this.account.tenantId !== null) claims.tenant_id = this.account.tenantId;
        return HttpResponse.json({ token: fakeJwt(claims) });
      }),
      http.post("*/auth/change-password", async ({ request }) => {
        const body = await this.record("change-password", request);
        if (!this.signedIn) return this.unauthorized();
        if (body?.currentPassword !== this.account.password) {
          return HttpResponse.json(
            { code: "INVALID_PASSWORD", message: "Invalid password" },
            { status: 400 },
          );
        }
        this.account.password = String(body.newPassword);
        return HttpResponse.json({ token: "session-token-2", user: this.user() });
      }),
      http.post("*/auth/change-email", async ({ request }) => {
        await this.record("change-email", request);
        if (!this.signedIn) return this.unauthorized();
        return HttpResponse.json({ status: true });
      }),
      http.post("*/auth/invitation/set-password", async ({ request }) => {
        const body = await this.record("invitation-set-password", request);
        const token = typeof body?.token === "string" ? body.token : "";
        if (!this.invitationTokens.delete(token)) {
          return HttpResponse.json(
            { code: "INVALID_TOKEN", message: "Invalid token" },
            { status: 400 },
          );
        }
        const newPassword = body?.newPassword;
        this.account.password = typeof newPassword === "string" ? newPassword : "";
        this.signedIn = true;
        return HttpResponse.json({ user: { id: this.account.id, email: this.account.email } });
      }),
      http.post("*/auth/reset-password", async ({ request }) => {
        const body = await this.record("reset-password", request);
        const token = typeof body?.token === "string" ? body.token : "";
        if (!this.resetTokens.delete(token)) {
          return HttpResponse.json(
            { code: "INVALID_TOKEN", message: "Invalid token" },
            { status: 400 },
          );
        }
        const newPassword = body?.newPassword;
        this.account.password = typeof newPassword === "string" ? newPassword : "";
        return HttpResponse.json({ status: true });
      }),
    ];
  }
}
