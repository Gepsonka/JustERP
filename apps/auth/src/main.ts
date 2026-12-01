/**
 * Entry point: `pnpm --filter @justerp/auth start` (or the Docker image).
 *
 * Connects as `erp_auth` with `identity` on the search path, so BetterAuth
 * reads and writes only the identity tables the platform migrations
 * created. The sidecar never migrates the schema itself.
 */
import pg from "pg";
import { createAuth, databaseClaims } from "./auth.ts";
import { loadSettings } from "./config.ts";
import { createMailer } from "./mailer.ts";
import { IDENTITY_SCHEMA } from "./schema.ts";
import { createAuthServer } from "./server.ts";

const settings = loadSettings();
const pool = new pg.Pool({
  connectionString: settings.databaseUrl,
  options: `-c search_path=${IDENTITY_SCHEMA}`,
  max: 10,
});
const mailer = createMailer(settings.smtp);
const auth = createAuth(settings, { database: pool, claims: databaseClaims(pool), mailer });

const server = createAuthServer({
  auth,
  settings,
  mailer,
  ready: async () => {
    await pool.query("select 1");
    return true;
  },
});

server.listen(settings.port, () => {
  console.log(
    `auth sidecar listening on :${settings.port} (public ${settings.publicUrl}${settings.basePath}, mail ${mailer === null ? "off" : "on"}, internal API ${settings.internalSecret === "" ? "off" : "on"})`,
  );
});

function shutdown(): void {
  server.close(() => void pool.end().finally(() => process.exit(0)));
}
process.on("SIGTERM", shutdown);
process.on("SIGINT", shutdown);
