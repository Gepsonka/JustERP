/**
 * Password length rules shared by every path that sets a password:
 * sign-up and reset (BetterAuth), the invitation endpoint, and the
 * engine-only internal API.
 */
export const MIN_PASSWORD_LENGTH = 8;
export const MAX_PASSWORD_LENGTH = 128;

/** Whether a password satisfies the length rules. */
export function validPasswordLength(password: string): boolean {
  return password.length >= MIN_PASSWORD_LENGTH && password.length <= MAX_PASSWORD_LENGTH;
}
