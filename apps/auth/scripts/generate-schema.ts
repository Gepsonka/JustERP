/**
 * Print the SQL BetterAuth's own migration generator (the code path behind
 * `auth generate` for the Kysely adapter) would run for the sidecar's
 * options, against an EMPTY scratch database given in `SCHEMA_DATABASE_URL`.
 *
 * Used once to write the identity tables (`db/identity/migrations/`), and
 * again whenever a plugin is enabled: paste the output into a new
 * identity-database migration (snake_case columns come from `src/schema.ts`).
 * The sidecar never runs this at runtime.
 *
 *   SCHEMA_DATABASE_URL=postgresql://... node scripts/generate-schema.ts
 */
import { getMigrations } from "better-auth/db/migration";
import pg from "pg";
import { authOptions } from "../src/auth.ts";
import { loadSettings } from "../src/config.ts";
import { IDENTITY_SCHEMA } from "../src/schema.ts";

const url = process.env.SCHEMA_DATABASE_URL ?? "";
if (url === "") throw new Error("SCHEMA_DATABASE_URL is not configured");
const pool = new pg.Pool({ connectionString: url, options: `-c search_path=${IDENTITY_SCHEMA}` });
await pool.query(`create schema if not exists ${IDENTITY_SCHEMA}`);
const settings = loadSettings({
  AUTH_PUBLIC_URL: "http://127.0.0.1:7527",
  AUTH_DATABASE_URL: url,
  AUTH_SECRET: "schema-generation-only-secret-0123456789",
  JWT_ISS: "schema",
  JWT_AUD: "schema",
});
const { compileMigrations } = await getMigrations(authOptions(settings, { database: pool }));
console.log(await compileMigrations());
await pool.end();
