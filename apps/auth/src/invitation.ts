/**
 * Invitation links: the invitee chooses a password with the token from
 * the email and is signed in, without typing their address.
 *
 * The internal API stores one single-use token per invitation
 * (`invitation:<token>`, value = the invitee's user id). The public
 * endpoint `POST /auth/invitation/set-password` resolves the user from
 * that token server-side, so the email never appears in the link or the
 * form. Following the link proves the invitee owns the address, so it is
 * marked verified; any other session of the user ends; a new session
 * cookie is set. A wrong, reused or expired token gets 400.
 */
import type { BetterAuthPlugin } from "better-auth";
import { APIError, createAuthEndpoint } from "better-auth/api";
import { setSessionCookie } from "better-auth/cookies";

/** Verification identifier of an invitation token. */
export function invitationIdentifier(token: string): string {
  return `invitation:${token}`;
}

/** Path of the public endpoint (under the BetterAuth base path). */
export const INVITATION_SET_PASSWORD_PATH = "/invitation/set-password";

const MIN_PASSWORD_LENGTH = 8;
const MAX_PASSWORD_LENGTH = 128;

function invalidToken(): APIError {
  return new APIError("BAD_REQUEST", { code: "INVALID_TOKEN", message: "Invalid token" });
}

function stringField(body: unknown, name: string): string | null {
  if (typeof body !== "object" || body === null) return null;
  const value = (body as Record<string, unknown>)[name];
  return typeof value === "string" ? value : null;
}

/** The BetterAuth plugin serving the invitation set-password endpoint. */
export function invitationPlugin(): BetterAuthPlugin {
  return {
    id: "justerp-invitation",
    endpoints: {
      setInvitationPassword: createAuthEndpoint(
        INVITATION_SET_PASSWORD_PATH,
        { method: "POST" },
        async (ctx) => {
          const token = stringField(ctx.body, "token");
          const newPassword = stringField(ctx.body, "newPassword");
          if (token === null || token === "") throw invalidToken();
          if (
            newPassword === null ||
            newPassword.length < MIN_PASSWORD_LENGTH ||
            newPassword.length > MAX_PASSWORD_LENGTH
          ) {
            throw new APIError("BAD_REQUEST", {
              code: "INVALID_PASSWORD",
              message: `Password needs ${MIN_PASSWORD_LENGTH} to ${MAX_PASSWORD_LENGTH} characters`,
            });
          }
          const adapter = ctx.context.internalAdapter;
          const identifier = invitationIdentifier(token);
          const verification = await adapter.findVerificationValue(identifier);
          if (!verification || verification.expiresAt < new Date()) throw invalidToken();
          // Single use: whoever consumes the token first wins.
          if (!(await adapter.consumeVerificationValue(identifier))) throw invalidToken();
          const user = await adapter.findUserById(verification.value);
          if (!user) throw invalidToken();

          const hash = await ctx.context.password.hash(newPassword);
          if (await adapter.findCredentialAccount(user.id)) {
            await adapter.updatePassword(user.id, hash);
          } else {
            await adapter.createAccount({
              userId: user.id,
              providerId: "credential",
              accountId: user.id,
              password: hash,
            });
          }
          const verified = user.emailVerified ? user : { ...user, emailVerified: true };
          if (!user.emailVerified) await adapter.updateUser(user.id, { emailVerified: true });
          await adapter.deleteUserSessions(user.id);
          const session = await adapter.createSession(user.id);
          await setSessionCookie(ctx, { session, user: verified });
          return ctx.json({ user: { id: user.id, email: user.email } });
        },
      ),
    },
  };
}
