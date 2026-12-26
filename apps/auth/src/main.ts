/**
 * Entry point: `pnpm --filter @justerp/auth start` (or the Docker image).
 *
 * Connects as `erp_auth` to the identity database (`AUTH_DATABASE_URL`, its
 * own database next to the main one) with `identity` on the search path, so
 * BetterAuth reads and writes only the identity tables its migrations
 * (`db/identity/migrations/`) created. The sidecar never migrates the schema
 * itself and reads no kernel table: token claims come from the engine's
 * internal API (`ENGINE_INTERNAL_URL`).
 */
import pg from "pg";
import { createAuth, engineClaims, engineServiceAccounts } from "./auth.ts";
import { loadSettings } from "./config.ts";
import { createMailer } from "./mailer.ts";
import { IDENTITY_SCHEMA } from "./schema.ts";
import { createInternalServer, createPublicServer } from "./server.ts";

const settings = loadSettings();
const pool = new pg.Pool({
  connectionString: settings.databaseUrl,
  options: `-c search_path=${IDENTITY_SCHEMA}`,
  max: 10,
});
// An idle client whose connection Postgres drops (a database restart or
// recreate, pg_terminate_backend) emits "error" on the pool. Unhandled, that
// kills the sidecar; the pool already discards the broken client and the next
// query opens a fresh connection, so log it and keep serving.
pool.on("error", (error) => {
  console.error(`auth sidecar: idle database connection lost: ${error.message}`);
});
const mailer = createMailer(settings.smtp);
const claims = engineClaims(settings.engineInternalUrl, settings.internalSecret);
const serviceAccounts = engineServiceAccounts(settings.engineInternalUrl, settings.internalSecret);
const auth = createAuth(settings, { database: pool, claims, serviceAccounts, mailer });

const deps = {
  auth,
  settings,
  mailer,
  ready: async () => {
    await pool.query("select 1");
    return true;
  },
};
const publicServer = createPublicServer(deps);
const internalServer = createInternalServer(deps);

publicServer.listen(settings.port, settings.host, () => {
  console.log(
    `auth sidecar public on ${settings.host}:${settings.port} (${settings.publicUrl}${settings.basePath}, mail ${mailer === null ? "off" : "on"})`,
  );
});
internalServer.listen(settings.internalPort, settings.internalHost, () => {
  console.log(
    `auth sidecar internal API on ${settings.internalHost}:${settings.internalPort} (${settings.internalSecret === "" ? "off: AUTH_INTERNAL_SECRET unset" : "on"})`,
  );
});

function shutdown(): void {
  internalServer.close();
  publicServer.close(() => void pool.end().finally(() => process.exit(0)));
}
process.on("SIGTERM", shutdown);
process.on("SIGINT", shutdown);
