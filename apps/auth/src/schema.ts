/**
 * Table and column names of the BetterAuth schema in Postgres.
 *
 * The tables live in the `identity` schema of the identity database (its
 * own database, `<main>_identity`) and are created by its migrations
 * (`db/identity/migrations/0001_identity.sql`), never by the sidecar at
 * runtime. Columns are snake_case like every other platform
 * table; BetterAuth's camelCase field names map onto them here. The
 * schema-drift test (`tests/schema-drift.test.ts`) fails when this
 * mapping, the enabled plugins and the migration disagree.
 */

/** Postgres schema (in the identity database) holding every BetterAuth table. */
export const IDENTITY_SCHEMA = "identity";

/** camelCase field name to snake_case column name. */
export function snakeCase(field: string): string {
  return field.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);
}

function columns<const T extends readonly string[]>(...fields: T): Record<T[number], string> {
  return Object.fromEntries(fields.map((field) => [field, snakeCase(field)])) as Record<
    T[number],
    string
  >;
}

export const userFields = columns("emailVerified", "createdAt", "updatedAt");

/** Extra user column the sidecar maintains: the directory shows the last sign-in. */
export const userAdditionalFields = {
  lastSignInAt: {
    type: "date",
    required: false,
    input: false,
    fieldName: "last_sign_in_at",
  },
} as const;

export const sessionFields = columns(
  "expiresAt",
  "createdAt",
  "updatedAt",
  "ipAddress",
  "userAgent",
  "userId",
);

export const accountFields = columns(
  "accountId",
  "providerId",
  "userId",
  "accessToken",
  "refreshToken",
  "idToken",
  "accessTokenExpiresAt",
  "refreshTokenExpiresAt",
  "createdAt",
  "updatedAt",
);

export const verificationFields = columns("expiresAt", "createdAt", "updatedAt");

export const rateLimitFields = columns("lastRequest");

export const jwksFields = columns("publicKey", "privateKey", "createdAt", "expiresAt");
