/**
 * The connection pool for the identity database.
 *
 * One connection stays open. The pool closes idle ones after 10 seconds, so
 * without that every quiet spell ended with the next person waiting for a name
 * lookup and a new connection, however ready `/health` said the sidecar was.
 */
import pg from "pg";
import { IDENTITY_SCHEMA } from "./schema.ts";

/** A connection that cannot be opened (or got from a busy pool) fails after this long. */
export const CONNECT_TIMEOUT_MS = 10_000;

export function identityPoolConfig(databaseUrl: string): pg.PoolConfig {
  return {
    connectionString: databaseUrl,
    options: `-c search_path=${IDENTITY_SCHEMA}`,
    min: 1,
    max: 10,
    connectionTimeoutMillis: CONNECT_TIMEOUT_MS,
    // The connection that stays open must not be dropped silently on the way.
    keepAlive: true,
  };
}

export function createIdentityPool(databaseUrl: string): pg.Pool {
  const pool = new pg.Pool(identityPoolConfig(databaseUrl));
  // An idle client whose connection Postgres drops (a database restart or
  // recreate, pg_terminate_backend) emits "error" on the pool. Unhandled, that
  // kills the sidecar; the pool already discards the broken client and the next
  // query opens a fresh connection, so log it and keep serving.
  pool.on("error", (error) => {
    console.error(`auth sidecar: idle database connection lost: ${error.message}`);
  });
  return pool;
}
