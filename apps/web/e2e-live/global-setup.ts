/**
 * Global setup for the live-stack pilot project (issue #58).
 *
 * Creates one pilot tenant on the ticket's own Supabase stack through
 * `apps/api/tests/pilot_seed.py` (real Auth users, activation-service
 * enablement, API-seeded masters) and writes the non-secret summary to
 * `test-results/pilot-live.json` for the specs. The pilot password
 * travels via `process.env.PILOT_PASSWORD` only (set here when the
 * caller did not export one; workers inherit it) and is never printed,
 * logged or written to disk.
 *
 * Without a stack (no `DATABASE_URL`/`SUPABASE_URL` in the environment
 * or the stack files) writes a `skipped` flag and returns; specs call
 * `test.skip()`. With `CI` set that absence is a hard failure so the
 * exit-criterion job can never pass without testing anything.
 */
import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";
import { stackEnv } from "./stack-env.js";

const run = promisify(execFile);
const thisDir = dirname(fileURLToPath(import.meta.url));
const webDir = resolve(thisDir, "..");
const repoRoot = resolve(webDir, "..", "..");
const outDir = resolve(webDir, "test-results");
const outFile = resolve(outDir, "pilot-live.json");

async function globalSetup(): Promise<void> {
  mkdirSync(outDir, { recursive: true });
  const databaseUrl = stackEnv("DATABASE_URL");
  const supabaseUrl = stackEnv("SUPABASE_URL");
  if (databaseUrl === "" || supabaseUrl === "") {
    if (process.env["CI"] !== undefined && process.env["CI"] !== "") {
      throw new Error("live Supabase stack absent (CI requires it): refusing to skip");
    }
    writeFileSync(outFile, JSON.stringify({ skipped: true }, null, 2) + "\n");
    return;
  }
  const slug = `pilot-live-${Date.now().toString(36)}-${randomBytes(3).toString("hex")}`;
  const password =
    stackEnv("PILOT_PASSWORD") !== ""
      ? stackEnv("PILOT_PASSWORD")
      : `Pilot-Live-${randomBytes(9).toString("base64url")}!`;
  // Workers inherit the parent environment, so the specs read the same
  // password from `process.env` without it touching the summary file.
  process.env["PILOT_PASSWORD"] = password;
  const summaryFile = resolve(outDir, "pilot-live-summary.json");
  const env = {
    ...process.env,
    DATABASE_URL: databaseUrl,
    ENGINE_DATABASE_URL: stackEnv("ENGINE_DATABASE_URL"),
    SUPABASE_URL: supabaseUrl,
    SUPABASE_SERVICE_ROLE_KEY: stackEnv("SUPABASE_SERVICE_ROLE_KEY"),
    PILOT_PASSWORD: password,
  };
  // Never log env or args: the password travels in `env` only.
  await run(
    "uv",
    [
      "run",
      "--no-sync",
      "python",
      "apps/api/tests/pilot_seed.py",
      "--slug",
      slug,
      "--out",
      summaryFile,
    ],
    { cwd: repoRoot, env, timeout: 180_000 },
  );
  const summary = JSON.parse(readFileSync(summaryFile, "utf8")) as Record<string, unknown>;
  const forSpecs = {
    skipped: false,
    slug: summary["slug"],
    tenant_id: summary["tenant_id"],
    users: summary["users"],
    customer_id: summary["customer_id"],
    supplier_id: summary["supplier_id"],
    item_a_id: summary["item_a_id"],
    item_b_id: summary["item_b_id"],
    warehouse_id: summary["warehouse_id"],
  };
  writeFileSync(outFile, JSON.stringify(forSpecs, null, 2) + "\n");
  try {
    // The summary file duplicates the pilot ids; keep only the spec file.
    rmSync(summaryFile, { force: true });
  } catch {
    // Missing file is fine.
  }
}

export default globalSetup;
