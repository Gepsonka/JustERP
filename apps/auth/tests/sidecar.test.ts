/**
 * The sidecar end to end over the in-memory adapter: the internal admin
 * API, invitations and recovery through the mailer, password sign-in,
 * and the ES256 access tokens with the kernel claims.
 */
import { createLocalJWKSet, decodeProtectedHeader, jwtVerify } from "jose";
import { describe, expect, it } from "vitest";
import { authorized, internalHandler, type InternalResponse } from "../src/internal.ts";
import {
  INTERNAL_SECRET,
  WEB_URL,
  cookieFrom,
  memoryAuth,
  publicCall,
  testSettings,
  type TestAuth,
} from "./helpers.ts";

function internal(target: TestAuth) {
  const handle = internalHandler(target);
  return (method: string, path: string, body?: unknown, secret = INTERNAL_SECRET) =>
    handle({
      method,
      path: `/internal/v1${path}`,
      authorization: secret === "" ? undefined : `Bearer ${secret}`,
      body,
    });
}

function bodyOf(response: InternalResponse): Record<string, unknown> {
  return response.body as Record<string, unknown>;
}

async function provision(target: TestAuth, email: string, password = "correct-horse-1") {
  const call = internal(target);
  const created = await call("POST", "/users", { email, password, email_verified: true });
  expect(created.status).toBe(201);
  return String(bodyOf(created).id);
}

async function signIn(target: TestAuth, email: string, password = "correct-horse-1") {
  return publicCall(target.auth, "/sign-in/email", { body: { email, password } });
}

async function accessToken(target: TestAuth, cookie: string): Promise<string> {
  const response = await publicCall(target.auth, "/token", { cookie });
  expect(response.status).toBe(200);
  return ((await response.json()) as { token: string }).token;
}

describe("internal API authentication", () => {
  it("refuses every call while AUTH_INTERNAL_SECRET is unset", async () => {
    const target = memoryAuth({ settings: testSettings({ AUTH_INTERNAL_SECRET: "" }) });
    const response = await internal(target)("GET", "/config", undefined, "");
    expect(response.status).toBe(503);
    expect(bodyOf(response).code).toBe("internal_api_disabled");
  });

  it("rejects a missing or wrong secret", async () => {
    const call = internal(memoryAuth());
    expect((await call("GET", "/config", undefined, "")).status).toBe(401);
    expect((await call("GET", "/config", undefined, "wrong")).status).toBe(401);
  });

  it("compares the bearer secret exactly", () => {
    expect(authorized("s3cret", "Bearer s3cret")).toBe(true);
    expect(authorized("s3cret", "bearer s3cret")).toBe(true);
    expect(authorized("s3cret", "Bearer s3cre")).toBe(false);
    expect(authorized("s3cret", "Basic s3cret")).toBe(false);
    expect(authorized("", "Bearer ")).toBe(false);
  });

  it("answers unknown internal paths with 404", async () => {
    expect((await internal(memoryAuth())("GET", "/nothing")).status).toBe(404);
  });
});

describe("configuration for the invitation gate", () => {
  it("reports sign-up, verification and mail", async () => {
    const response = await internal(memoryAuth({ mail: false }))("GET", "/config");
    expect(response).toEqual({
      status: 200,
      body: { signup_enabled: false, email_verification_required: true, mail_enabled: false },
    });
  });

  it("follows AUTH_SIGNUP_ENABLED and AUTH_REQUIRE_EMAIL_VERIFICATION", async () => {
    const settings = testSettings({
      AUTH_SIGNUP_ENABLED: "true",
      AUTH_REQUIRE_EMAIL_VERIFICATION: "false",
    });
    const response = await internal(memoryAuth({ settings }))("GET", "/config");
    expect(bodyOf(response)).toMatchObject({
      signup_enabled: true,
      email_verification_required: false,
      mail_enabled: true,
    });
  });

  it("keeps public sign-up closed by default", async () => {
    const target = memoryAuth();
    const response = await publicCall(target.auth, "/sign-up/email", {
      body: { email: "stranger@example.com", password: "correct-horse-1", name: "Stranger" },
    });
    expect(response.status).toBeGreaterThanOrEqual(400);
  });
});

describe("provisioning", () => {
  it("creates a user that can sign in, and refuses a duplicate", async () => {
    const target = memoryAuth();
    const id = await provision(target, "Ada@Example.com");
    const read = await internal(target)("GET", `/users/${id}`);
    expect(bodyOf(read)).toMatchObject({ id, email: "ada@example.com", email_verified: true });

    const again = await internal(target)("POST", "/users", { email: "ada@example.com" });
    expect(again.status).toBe(409);
    expect((await signIn(target, "ada@example.com")).status).toBe(200);
  });

  it("validates the address and the password length", async () => {
    const call = internal(memoryAuth());
    expect((await call("POST", "/users", { email: "not-an-address" })).status).toBe(422);
    expect(
      (await call("POST", "/users", { email: "a@example.com", password: "short" })).status,
    ).toBe(422);
  });

  it("refuses password sign-in before the address is verified", async () => {
    const target = memoryAuth();
    await internal(target)("POST", "/users", {
      email: "pending@example.com",
      password: "correct-horse-1",
    });
    expect((await signIn(target, "pending@example.com")).status).toBe(403);
  });

  it("answers a repeated creation with the user the first one made", async () => {
    const target = memoryAuth();
    const call = internal(target);
    const request = {
      id: "3b1f0c52-7a4e-4d0b-9c1d-5e6f7a8b9c0d",
      email: "lost@example.com",
      password: "correct-horse-1",
      email_verified: true,
    };
    const first = await call("POST", "/users", request);
    expect(first.status).toBe(201);
    expect(bodyOf(first).id).toBe(request.id);
    const repeated = await call("POST", "/users", request);
    expect(repeated.status).toBe(200);
    expect(bodyOf(repeated)).toEqual(bodyOf(first));
    const lookup = await call("POST", "/users/lookup", { email: request.email });
    expect(bodyOf(lookup).users).toHaveLength(1);
    const signedIn = await publicCall(target.auth, "/sign-in/email", {
      body: { email: request.email, password: request.password },
    });
    expect(signedIn.status).toBe(200);
  });

  it("asks for patience while the first copy of a request is still at work", async () => {
    const target = memoryAuth();
    const call = internal(target);
    const request = {
      id: "3b1f0c52-7a4e-4d0b-9c1d-5e6f7a8b9c0e",
      email: "twice@example.com",
      password: "correct-horse-1",
    };
    await call("POST", "/users", request);
    const ctx = await target.auth.$context;
    // As if the first request had not got to the password yet.
    await ctx.internalAdapter.deleteAccounts(request.id);
    const early = await call("POST", "/users", request);
    expect(early.status).toBe(503);
    expect(bodyOf(early).code).toBe("user_pending");
  });

  it("does not take somebody else's address for a repeated creation", async () => {
    const call = internal(memoryAuth());
    const taken = await call("POST", "/users", { email: "taken@example.com" });
    const own = "3b1f0c52-7a4e-4d0b-9c1d-5e6f7a8b9c10";
    expect((await call("POST", "/users", { id: own, email: "own@example.com" })).status).toBe(201);
    const mixed = await call("POST", "/users", { id: own, email: "taken@example.com" });
    expect(mixed.status).toBe(409);
    expect(bodyOf(mixed).id).not.toBe(bodyOf(taken).id);
    const other = await call("POST", "/users", {
      id: "3b1f0c52-7a4e-4d0b-9c1d-5e6f7a8b9c0f",
      email: "taken@example.com",
    });
    expect(other.status).toBe(409);
    expect(bodyOf(other).code).toBe("user_exists");
    expect((await call("POST", "/users", { id: "7", email: "x@example.com" })).status).toBe(422);
  });

  it("refuses an id that belongs to another address", async () => {
    const call = internal(memoryAuth());
    const id = "3b1f0c52-7a4e-4d0b-9c1d-5e6f7a8b9c11";
    const first = await call("POST", "/users", { id, email: "first@example.com" });
    expect(first.status).toBe(201);
    const second = await call("POST", "/users", { id, email: "second@example.com" });
    expect(second.status).toBe(409);
    expect(bodyOf(second)).toMatchObject({ code: "id_taken" });
    const lookup = await call("POST", "/users/lookup", { email: "second@example.com" });
    expect(bodyOf(lookup).users).toEqual([]);
  });

  it("refuses an id that another request took a moment earlier", async () => {
    const target = memoryAuth();
    const id = "3b1f0c52-7a4e-4d0b-9c1d-5e6f7a8b9c12";
    const ctx = await target.auth.$context;
    const create = ctx.internalAdapter.createUser;
    // As on Postgres: the other user is saved first, then the key is a duplicate.
    ctx.internalAdapter.createUser = (async (user: { name: string }, source: never) => {
      await create({ ...user, id, email: "faster@example.com" }, source);
      throw new Error("duplicate key value violates unique constraint");
    }) as typeof create;
    const late = await internal(target)("POST", "/users", { id, email: "late@example.com" });
    expect(late.status).toBe(409);
    expect(bodyOf(late).code).toBe("id_taken");
  });

  it("deletes users and reports unknown ids", async () => {
    const target = memoryAuth();
    const id = await provision(target, "gone@example.com");
    expect((await internal(target)("DELETE", `/users/${id}`)).status).toBe(204);
    expect((await internal(target)("GET", `/users/${id}`)).status).toBe(404);
    expect((await internal(target)("GET", "/users/not-a-uuid")).status).toBe(404);
  });
});

describe("invitations", () => {
  it("is unavailable without a mailer and creates nothing", async () => {
    const target = memoryAuth({ mail: false });
    const response = await internal(target)("POST", "/invitations", { email: "new@example.com" });
    expect(response.status).toBe(503);
    expect(bodyOf(response).code).toBe("mail_unavailable");
    expect((await internal(target)("POST", "/users", { email: "new@example.com" })).status).toBe(
      201,
    );
  });

  it("mails a link whose token alone sets the password and signs the invitee in", async () => {
    const target = memoryAuth();
    const invited = await internal(target)("POST", "/invitations", { email: "new@example.com" });
    expect(invited.status).toBe(201);
    expect(bodyOf(invited).email_verified).toBe(false);

    const mail = target.mailer?.sent.at(-1);
    expect(mail?.to).toBe("new@example.com");
    expect(mail?.text).toContain(`${WEB_URL}/accept-invitation?token=`);
    // The address never travels in the link.
    expect(mail?.text).not.toContain("email=");
    expect(mail?.text.match(/https?:\/\/\S+/)?.[0]).not.toContain("new%40example.com");

    const token = target.mailer?.lastToken();
    const accepted = await publicCall(target.auth, "/invitation/set-password", {
      body: { token, newPassword: "invited-pass-1" },
    });
    expect(accepted.status).toBe(200);
    expect(((await accepted.json()) as { user: { email: string } }).user.email).toBe(
      "new@example.com",
    );
    // Signed in by the same response: the cookie mints an access token.
    expect((await publicCall(target.auth, "/token", { cookie: cookieFrom(accepted) })).status).toBe(
      200,
    );
    const id = String(bodyOf(invited).id);
    expect(bodyOf(await internal(target)("GET", `/users/${id}`)).email_verified).toBe(true);
    expect((await signIn(target, "new@example.com", "invited-pass-1")).status).toBe(200);

    // Single use: the same token is refused afterwards.
    const reused = await publicCall(target.auth, "/invitation/set-password", {
      body: { token, newPassword: "another-pass-1" },
    });
    expect(reused.status).toBe(400);
  });

  it("refuses a wrong token, a short password and recovery-only use of the token", async () => {
    const target = memoryAuth();
    await internal(target)("POST", "/invitations", { email: "new@example.com" });
    const token = target.mailer?.lastToken();
    const wrong = await publicCall(target.auth, "/invitation/set-password", {
      body: { token: "not-the-token", newPassword: "invited-pass-1" },
    });
    expect(wrong.status).toBe(400);
    const short = await publicCall(target.auth, "/invitation/set-password", {
      body: { token, newPassword: "short" },
    });
    expect(short.status).toBe(400);
    // An invitation token is not a recovery token.
    const asRecovery = await publicCall(target.auth, "/reset-password", {
      body: { token, newPassword: "invited-pass-1" },
    });
    expect(asRecovery.status).toBe(400);
  });

  it("refuses an expired invitation token", async () => {
    const target = memoryAuth();
    await internal(target)("POST", "/invitations", { email: "late@example.com" });
    const token = target.mailer?.lastToken() ?? "";
    const context = await target.auth.$context;
    await context.internalAdapter.updateVerificationByIdentifier(`invitation:${token}`, {
      expiresAt: new Date(Date.now() - 1000),
    });
    const late = await publicCall(target.auth, "/invitation/set-password", {
      body: { token, newPassword: "invited-pass-1" },
    });
    expect(late.status).toBe(400);
  });

  it("refuses to invite a registered address", async () => {
    const target = memoryAuth();
    await provision(target, "taken@example.com");
    expect(
      (await internal(target)("POST", "/invitations", { email: "taken@example.com" })).status,
    ).toBe(409);
  });
});

describe("recovery, updates and sessions", () => {
  it("mails a recovery link to the web app's reset page", async () => {
    const target = memoryAuth();
    const id = await provision(target, "lost@example.com");
    expect((await internal(target)("POST", `/users/${id}/recovery`)).status).toBe(204);
    expect(target.mailer?.sent.at(-1)?.text).toContain(`${WEB_URL}/reset-password?token=`);
  });

  it("reports recovery unavailable without a mailer", async () => {
    const target = memoryAuth({ mail: false });
    const id = await provision(target, "lost@example.com");
    expect((await internal(target)("POST", `/users/${id}/recovery`)).status).toBe(503);
  });

  it("changes the email and the password", async () => {
    const target = memoryAuth();
    const id = await provision(target, "old@example.com");
    const updated = await internal(target)("PATCH", `/users/${id}`, {
      email: "renamed@example.com",
      password: "brand-new-pass-1",
    });
    expect(bodyOf(updated).email).toBe("renamed@example.com");
    expect((await signIn(target, "renamed@example.com", "brand-new-pass-1")).status).toBe(200);
    expect((await signIn(target, "renamed@example.com")).status).toBe(401);
  });

  it("refuses an email another user holds", async () => {
    const target = memoryAuth();
    const id = await provision(target, "one@example.com");
    await provision(target, "two@example.com");
    const response = await internal(target)("PATCH", `/users/${id}`, { email: "two@example.com" });
    expect(response.status).toBe(409);
  });

  it("revokes every session of a user", async () => {
    const target = memoryAuth();
    const id = await provision(target, "busy@example.com");
    const first = cookieFrom(await signIn(target, "busy@example.com"));
    await signIn(target, "busy@example.com");
    const revoked = await internal(target)("POST", `/users/${id}/revoke-sessions`);
    expect(bodyOf(revoked).revoked).toBe(2);
    expect((await publicCall(target.auth, "/token", { cookie: first })).status).toBe(401);
  });

  it("leaves sessions alone that began after the given time", async () => {
    const target = memoryAuth();
    const id = await provision(target, "back@example.com");
    const path = `/users/${id}/revoke-sessions`;
    const old = cookieFrom(await signIn(target, "back@example.com"));
    await new Promise((resolve) => setTimeout(resolve, 5));
    const before = new Date().toISOString();
    const recent = cookieFrom(await signIn(target, "back@example.com"));
    expect(bodyOf(await internal(target)("POST", path, { before })).revoked).toBe(1);
    expect((await publicCall(target.auth, "/token", { cookie: old })).status).toBe(401);
    expect((await publicCall(target.auth, "/token", { cookie: recent })).status).toBe(200);
    expect((await internal(target)("POST", path, { before: "yesterday" })).status).toBe(422);
  });
});

describe("access tokens", () => {
  it("are ES256 JWTs with the issuer, audience, email and kernel claims", async () => {
    const target = memoryAuth({
      claims: async (userId) => ({
        tenant_id: "tenant-for-" + userId,
        principal_type: "user",
        roles: ["Tenant Admin"],
        platform_admin: false,
      }),
    });
    const id = await provision(target, "claims@example.com");
    const token = await accessToken(target, cookieFrom(await signIn(target, "claims@example.com")));

    expect(decodeProtectedHeader(token).alg).toBe("ES256");
    const jwks = (await (await publicCall(target.auth, "/jwks")).json()) as {
      keys: Parameters<typeof createLocalJWKSet>[0]["keys"];
    };
    const { payload } = await jwtVerify(token, createLocalJWKSet({ keys: jwks.keys }), {
      issuer: target.settings.jwtIssuer,
      audience: target.settings.jwtAudience,
    });
    expect(payload).toMatchObject({
      sub: id,
      email: "claims@example.com",
      tenant_id: `tenant-for-${id}`,
      principal_type: "user",
      roles: ["Tenant Admin"],
      platform_admin: false,
    });
    expect((payload.exp ?? 0) - (payload.iat ?? 0)).toBe(3600);
  });

  it("re-reads the claims for every token (tenant switch)", async () => {
    let tenant = "first";
    const target = memoryAuth({ claims: async () => ({ tenant_id: tenant }) });
    await provision(target, "switch@example.com");
    const cookie = cookieFrom(await signIn(target, "switch@example.com"));
    const before = await accessToken(target, cookie);
    tenant = "second";
    const after = await accessToken(target, cookie);
    const claim = (token: string) =>
      JSON.parse(Buffer.from(token.split(".")[1] ?? "", "base64url").toString()) as {
        tenant_id: string;
      };
    expect(claim(before).tenant_id).toBe("first");
    expect(claim(after).tenant_id).toBe("second");
  });

  it("rate-limits repeated sign-in attempts", async () => {
    const target = memoryAuth({ settings: testSettings({ AUTH_SIGN_IN_RATE_LIMIT: "3" }) });
    await provision(target, "limited@example.com");
    const statuses: number[] = [];
    for (let attempt = 0; attempt < 5; attempt += 1) {
      statuses.push((await signIn(target, "limited@example.com", "wrong-password")).status);
    }
    expect(statuses).toContain(429);
  });
});

describe("email change", () => {
  function linkIn(text: string | undefined): string {
    const url = /https?:\/\/\S+/.exec(text ?? "")?.[0];
    if (url === undefined) throw new Error("no link in the mail");
    return url;
  }

  it("confirms at the current address first, then verifies the new one", async () => {
    const target = memoryAuth();
    const id = await provision(target, "before@example.com");
    const cookie = cookieFrom(await signIn(target, "before@example.com"));
    const requested = await publicCall(target.auth, "/change-email", {
      body: { newEmail: "after@example.com", callbackURL: WEB_URL },
      cookie,
    });
    expect(requested.status).toBe(200);

    // Step 1: the CURRENT address is told and must confirm.
    const confirmation = target.mailer?.sent.at(-1);
    expect(confirmation?.to).toBe("before@example.com");
    expect(confirmation?.text).toContain("after@example.com");
    expect(bodyOf(await internal(target)("GET", `/users/${id}`)).email).toBe("before@example.com");
    const step1 = new URL(linkIn(confirmation?.text));
    await publicCall(target.auth, `${step1.pathname.replace(/^\/auth/, "")}${step1.search}`, {
      cookie,
    });

    // Step 2: the NEW address gets the verification link; following it changes the email.
    const verification = target.mailer?.sent.at(-1);
    expect(verification?.to).toBe("after@example.com");
    expect(bodyOf(await internal(target)("GET", `/users/${id}`)).email).toBe("before@example.com");
    const step2 = new URL(linkIn(verification?.text));
    await publicCall(target.auth, `${step2.pathname.replace(/^\/auth/, "")}${step2.search}`, {
      cookie,
    });
    expect(bodyOf(await internal(target)("GET", `/users/${id}`)).email).toBe("after@example.com");
  });
});

describe("invitation clean-up", () => {
  it("removes the new user when the invitation email fails", async () => {
    const target = memoryAuth();
    const failing = {
      send: () => Promise.reject(new Error("relay down")),
    };
    const call = internalHandler({ ...target, mailer: failing });
    const response = await call({
      method: "POST",
      path: "/internal/v1/invitations",
      authorization: `Bearer ${INTERNAL_SECRET}`,
      body: { email: "retry@example.com" },
    });
    expect(response.status).toBe(503);
    // Nothing is left behind: a later invitation or provisioning starts clean.
    expect((await internal(target)("POST", "/users", { email: "retry@example.com" })).status).toBe(
      201,
    );
  });
});

describe("invitation link hardening", () => {
  async function plantInvitationToken(target: TestAuth, userId: string): Promise<string> {
    const context = await target.auth.$context;
    const token = `planted${userId.replace(/-/g, "")}`;
    await context.internalAdapter.createVerificationValue({
      value: userId,
      identifier: `invitation:${token}`,
      expiresAt: new Date(Date.now() + 60_000),
    });
    return token;
  }

  async function redeem(target: TestAuth, token: string, origin?: string): Promise<Response> {
    return publicCall(target.auth, "/invitation/set-password", {
      body: { token, newPassword: "taken-over-1" },
      ...(origin === undefined ? {} : { origin }),
    });
  }

  it("never replaces an existing password, and keeps the owner's session", async () => {
    const target = memoryAuth();
    const id = await provision(target, "owner@example.com");
    const cookie = cookieFrom(await signIn(target, "owner@example.com"));
    const token = await plantInvitationToken(target, id);

    const response = await redeem(target, token);
    expect(response.status).toBe(400);
    expect(((await response.json()) as { code: string }).code).toBe("INVALID_TOKEN");
    expect((await publicCall(target.auth, "/token", { cookie })).status).toBe(200);
    expect((await signIn(target, "owner@example.com")).status).toBe(200);
    expect((await signIn(target, "owner@example.com", "taken-over-1")).status).toBe(401);
  });

  it("drops invitation links when the admin sets a password", async () => {
    const target = memoryAuth();
    const invited = await internal(target)("POST", "/invitations", { email: "late@example.com" });
    const token = target.mailer?.lastToken() ?? "";
    const id = String(bodyOf(invited).id);
    await internal(target)("PATCH", `/users/${id}`, { password: "admin-set-pass-1" });
    expect((await redeem(target, token)).status).toBe(400);
  });

  it("drops invitation links on a password reset and a password change", async () => {
    const target = memoryAuth();
    const id = await provision(target, "changer@example.com");
    const context = await target.auth.$context;

    const beforeChange = await plantInvitationToken(target, id);
    const cookie = cookieFrom(await signIn(target, "changer@example.com"));
    const changed = await publicCall(target.auth, "/change-password", {
      body: { currentPassword: "correct-horse-1", newPassword: "changed-pass-1" },
      cookie,
    });
    expect(changed.status).toBe(200);
    expect(
      await context.internalAdapter.findVerificationValue(`invitation:${beforeChange}`),
    ).toBeNull();

    const beforeReset = await plantInvitationToken(target, id);
    await internal(target)("POST", `/users/${id}/recovery`);
    const reset = await publicCall(target.auth, "/reset-password", {
      body: { token: target.mailer?.lastToken(), newPassword: "reset-pass-1" },
    });
    expect(reset.status).toBe(200);
    expect(
      await context.internalAdapter.findVerificationValue(`invitation:${beforeReset}`),
    ).toBeNull();
  });

  it("refuses a foreign Origin like sign-in does", async () => {
    const target = memoryAuth();
    await internal(target)("POST", "/invitations", { email: "csrf@example.com" });
    const token = target.mailer?.lastToken() ?? "";
    const foreign = await redeem(target, token, "https://evil.example");
    expect(foreign.status).toBe(403);
    expect(foreign.headers.getSetCookie()).toEqual([]);
    // The token survives the refused attempt and still works from the web origin.
    expect((await redeem(target, token)).status).toBe(200);
  });

  it("is rate-limited like sign-in", async () => {
    const target = memoryAuth({ settings: testSettings({ AUTH_SIGN_IN_RATE_LIMIT: "3" }) });
    const statuses: number[] = [];
    for (let attempt = 0; attempt < 5; attempt += 1) {
      statuses.push((await redeem(target, `wrong-${attempt}`)).status);
    }
    expect(statuses.slice(0, 3)).toEqual([400, 400, 400]);
    expect(statuses).toContain(429);
  });

  it("stops working when the kernel revokes the invitation", async () => {
    const target = memoryAuth();
    const invited = await internal(target)("POST", "/invitations", {
      email: "revoked@example.com",
    });
    const token = target.mailer?.lastToken() ?? "";
    const id = String(bodyOf(invited).id);
    expect((await internal(target)("DELETE", `/users/${id}/invitation`)).status).toBe(204);
    expect((await redeem(target, token)).status).toBe(400);
    expect(
      (await internal(target)("DELETE", "/users/00000000-0000-0000-0000-000000000000/invitation"))
        .status,
    ).toBe(404);
  });
});

describe("re-inviting", () => {
  async function redeem(target: TestAuth, token: string): Promise<Response> {
    return publicCall(target.auth, "/invitation/set-password", {
      body: { token, newPassword: "invited-pass-1" },
    });
  }

  it("mails a fresh link to a passwordless user after a revoke; the old link stays dead", async () => {
    const target = memoryAuth();
    const first = await internal(target)("POST", "/invitations", { email: "again@example.com" });
    const oldToken = target.mailer?.lastToken() ?? "";
    const id = String(bodyOf(first).id);
    expect((await internal(target)("DELETE", `/users/${id}/invitation`)).status).toBe(204);

    const again = await internal(target)("POST", "/invitations", { email: "again@example.com" });
    expect(again.status).toBe(200);
    expect(bodyOf(again).id).toBe(id);
    expect(target.mailer?.sent).toHaveLength(2);
    const newToken = target.mailer?.lastToken() ?? "";
    expect(newToken).not.toBe(oldToken);

    expect((await redeem(target, oldToken)).status).toBe(400);
    expect((await redeem(target, newToken)).status).toBe(200);
  });

  it("replaces an unused link when re-invited without a revoke", async () => {
    const target = memoryAuth();
    await internal(target)("POST", "/invitations", { email: "twice@example.com" });
    const oldToken = target.mailer?.lastToken() ?? "";
    expect(
      (await internal(target)("POST", "/invitations", { email: "twice@example.com" })).status,
    ).toBe(200);
    const newToken = target.mailer?.lastToken() ?? "";
    expect((await redeem(target, oldToken)).status).toBe(400);
    expect((await redeem(target, newToken)).status).toBe(200);
  });

  it("keeps the existing-account path for a user with a password (no link, even without mail)", async () => {
    const target = memoryAuth();
    await provision(target, "has-password@example.com");
    const sent = target.mailer?.sent.length ?? 0;
    expect(
      (await internal(target)("POST", "/invitations", { email: "has-password@example.com" }))
        .status,
    ).toBe(409);
    expect(target.mailer?.sent.length).toBe(sent);

    const noMail = memoryAuth({ mail: false });
    await provision(noMail, "has-password@example.com");
    expect(
      (await internal(noMail)("POST", "/invitations", { email: "has-password@example.com" }))
        .status,
    ).toBe(409);
  });
});

describe("user lookup", () => {
  const UNKNOWN = "00000000-0000-4000-8000-000000000000";

  it("returns the users for the given ids, skipping unknown and malformed ones", async () => {
    const target = memoryAuth();
    const ada = await provision(target, "ada@example.com");
    const bob = await provision(target, "bob@example.com");
    await provision(target, "carol@example.com");
    const response = await internal(target)("POST", "/users/lookup", {
      ids: [ada, UNKNOWN, "not-a-uuid", 42, bob, ada],
    });
    expect(response.status).toBe(200);
    const users = bodyOf(response).users as Record<string, unknown>[];
    expect(users.map((user) => user.email).sort()).toEqual(["ada@example.com", "bob@example.com"]);
    expect(users.find((user) => user.id === ada)).toEqual({
      id: ada,
      email: "ada@example.com",
      email_verified: true,
      created_at: expect.stringMatching(/^\d{4}-\d\d-\d\dT/) as unknown,
      last_sign_in_at: null,
    });
  });

  it("answers an empty list for no known ids", async () => {
    const call = internal(memoryAuth());
    expect(bodyOf(await call("POST", "/users/lookup", { ids: [] })).users).toEqual([]);
    expect(bodyOf(await call("POST", "/users/lookup", { ids: [UNKNOWN] })).users).toEqual([]);
  });

  it("finds a user by address, trimmed and case-insensitive", async () => {
    const target = memoryAuth();
    const id = await provision(target, "ada@example.com");
    // A row written with mixed case (not through the sidecar) still matches.
    const mixed = await provision(target, "mixed@example.com");
    const context = await target.auth.$context;
    await context.adapter.update({
      model: "user",
      where: [{ field: "id", value: mixed }],
      update: { email: "Mixed@Example.com" },
    });
    const call = internal(target);
    const byUpper = await call("POST", "/users/lookup", { email: "  ADA@Example.COM " });
    expect(byUpper.status).toBe(200);
    expect((bodyOf(byUpper).users as { id: string }[]).map((user) => user.id)).toEqual([id]);
    const byLower = await call("POST", "/users/lookup", { email: "mixed@example.com" });
    expect((bodyOf(byLower).users as { id: string }[]).map((user) => user.id)).toEqual([mixed]);
    const none = await call("POST", "/users/lookup", { email: "nobody@example.com" });
    expect(bodyOf(none).users).toEqual([]);
  });

  it.each([
    ["neither key", {}],
    ["both keys", { ids: [], email: "ada@example.com" }],
    ["ids that is not an array", { ids: "00000000-0000-4000-8000-000000000000" }],
    ["an email that is not a string", { email: 7 }],
    ["more than 1000 ids", { ids: Array.from({ length: 1001 }, () => UNKNOWN) }],
    ["no body", undefined],
  ])("refuses %s with 422", async (_, body) => {
    const response = await internal(memoryAuth())("POST", "/users/lookup", body);
    expect(response.status).toBe(422);
    expect(bodyOf(response).code).toBe("invalid_lookup");
  });

  it("accepts exactly 1000 ids", async () => {
    const response = await internal(memoryAuth())("POST", "/users/lookup", {
      ids: Array.from({ length: 1000 }, () => UNKNOWN),
    });
    expect(response.status).toBe(200);
  });
});

describe("session listing", () => {
  const UNKNOWN_USER = "00000000-0000-4000-8000-000000000001";

  async function sessionsOf(target: TestAuth, id: string) {
    const context = await target.auth.$context;
    return context.internalAdapter.listSessions(id);
  }

  async function setSession(target: TestAuth, sessionId: string, update: Record<string, Date>) {
    const context = await target.auth.$context;
    await context.adapter.update({
      model: "session",
      where: [{ field: "id", value: sessionId }],
      update,
    });
  }

  it("lists only active sessions, newest first, with the documented fields", async () => {
    const target = memoryAuth();
    const id = await provision(target, "busy@example.com");
    for (let count = 0; count < 4; count += 1) await signIn(target, "busy@example.com");
    const [expired, oldest, middle, newest] = await sessionsOf(target, id);
    if (!expired || !oldest || !middle || !newest) throw new Error("expected four sessions");
    const base = Date.now() - 60 * 60 * 1000;
    // Created in insertion order, so a listing that forgets to sort is caught.
    await setSession(target, expired.id, {
      createdAt: new Date(base + 1000),
      expiresAt: new Date(Date.now() - 1000),
    });
    await setSession(target, oldest.id, { createdAt: new Date(base + 2000) });
    await setSession(target, middle.id, { createdAt: new Date(base + 3000) });
    await setSession(target, newest.id, { createdAt: new Date(base + 4000) });

    const response = await internal(target)("GET", `/users/${id}/sessions`);
    expect(response.status).toBe(200);
    const sessions = bodyOf(response).sessions as Record<string, unknown>[];
    expect(sessions.map((session) => session.session_id)).toEqual([
      newest.id,
      middle.id,
      oldest.id,
    ]);
    const stored = (await sessionsOf(target, id)).find((session) => session.id === newest.id);
    if (!stored) throw new Error("newest session vanished");
    expect(sessions[0]).toEqual({
      session_id: newest.id,
      created_at: new Date(base + 4000).toISOString(),
      refreshed_at: new Date(stored.updatedAt).toISOString(),
      not_after: new Date(stored.expiresAt).toISOString(),
      ip: stored.ipAddress ?? null,
      user_agent: stored.userAgent ?? null,
    });
  });

  it("never returns a session token", async () => {
    const target = memoryAuth();
    const id = await provision(target, "secret@example.com");
    await signIn(target, "secret@example.com");
    await signIn(target, "secret@example.com");
    const tokens = (await sessionsOf(target, id)).map((session) => session.token);
    expect(tokens).toHaveLength(2);

    const response = await internal(target)("GET", `/users/${id}/sessions`);
    const sessions = bodyOf(response).sessions as Record<string, unknown>[];
    expect(sessions).toHaveLength(2);
    for (const session of sessions) {
      expect(Object.keys(session)).not.toContain("token");
    }
    const text = JSON.stringify(response.body);
    expect(text).not.toMatch(/token/i);
    for (const token of tokens) expect(text).not.toContain(token);
  });

  it("answers an empty list for a user without sessions and 404 for an unknown user", async () => {
    const target = memoryAuth();
    const id = await provision(target, "idle@example.com");
    const empty = await internal(target)("GET", `/users/${id}/sessions`);
    expect(empty).toEqual({ status: 200, body: { sessions: [] } });
    const unknown = await internal(target)("GET", `/users/${UNKNOWN_USER}/sessions`);
    expect(unknown.status).toBe(404);
    expect(bodyOf(unknown).code).toBe("unknown_user");
    expect((await internal(target)("GET", "/users/not-a-uuid/sessions")).status).toBe(404);
  });
});
