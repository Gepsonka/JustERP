/**
 * Global teardown for the live-stack pilot project (issue #58).
 *
 * Deletes the run's pilot tenant and its Auth users through
 * `pilot_seed.py --slug <slug> --cleanup` so live runs leave nothing behind.
 * Missing summary or stack env is not a failure (setup already skipped
 * or the stack is gone); `CI` still requires setup to have run, which
 * the setup itself enforces.
 */
import { execFile } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { stackEnv } from "./stack-env.js";

const run = promisify(execFile);
const thisDir = dirname(fileURLToPath(import.meta.url));
const webDir = resolve(thisDir, "..");
const repoRoot = resolve(webDir, "..", "..");
const outFile = resolve(webDir, "test-results", "pilot-live.json");

async function globalTeardown(): Promise<void> {
  let slug = "";
  try {
    const summary = JSON.parse(readFileSync(outFile, "utf8")) as {
      skipped?: boolean;
      slug?: string;
    };
    if (summary.skipped === true || typeof summary.slug !== "string") return;
    slug = summary.slug;
  } catch {
    return;
  }
  const databaseUrl = stackEnv("DATABASE_URL");
  const authUrl = stackEnv("AUTH_URL");
  if (databaseUrl === "" || authUrl === "") return;
  const env = {
    ...process.env,
    DATABASE_URL: databaseUrl,
    ENGINE_DATABASE_URL: stackEnv("ENGINE_DATABASE_URL"),
    AUTH_INTERNAL_URL: stackEnv("AUTH_INTERNAL_URL"),
    AUTH_INTERNAL_SECRET: stackEnv("AUTH_INTERNAL_SECRET"),
  };
  // Never log env or args.
  await run(
    "uv",
    ["run", "--no-sync", "python", "apps/api/tests/pilot_seed.py", "--slug", slug, "--cleanup"],
    { cwd: repoRoot, env, timeout: 180_000 },
  );
}

export default globalTeardown;
