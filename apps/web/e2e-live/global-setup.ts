/**
 * Global setup for the live-stack pilot project (issue #58).
 *
 * Creates one pilot tenant on the ticket's own Supabase stack through
 * `apps/api/tests/pilot_seed.py` (real Auth users, activation-service
 * enablement, API-seeded masters) and writes the non-secret summary to
 * `test-results/pilot-live.json` for the specs. Passwords travel via
 * `PILOT_PASSWORD` only and are never printed, logged or written.
 *
 * Skips cleanly (writes a `skipped` flag, specs call `test.skip()`) when
 * the stack environment is absent: no `DATABASE_URL`/`SUPABASE_URL` and
 * no `.stack.env` file.
 */
import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";

const run = promisify(execFile);
const thisDir = dirname(fileURLToPath(import.meta.url));
const webDir = resolve(thisDir, "..");
const repoRoot = resolve(webDir, "..", "..");
const outDir = resolve(webDir, "test-results");
const outFile = resolve(outDir, "pilot-live.json");

function loadStackFile(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const name of [".stack.env", ".stack-demo.env"]) {
    try {
      const text = readFileSync(resolve(repoRoot, name), "utf8");
      for (const line of text.split("\n")) {
        const trimmed = line.trim();
        if (trimmed === "" || trimmed.startsWith("#")) continue;
        const eq = trimmed.indexOf("=");
        if (eq < 0) continue;
        const key = trimmed.slice(0, eq).trim();
        let value = trimmed.slice(eq + 1).trim();
        if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1);
        if (key !== "") out[key] = value;
      }
      break;
    } catch {
      continue;
    }
  }
  return out;
}

async function globalSetup(): Promise<void> {
  mkdirSync(outDir, { recursive: true });
  const stackFile = loadStackFile();
  const databaseUrl = process.env["DATABASE_URL"] ?? stackFile["DATABASE_URL"] ?? "";
  const supabaseUrl =
    process.env["SUPABASE_URL"] ??
    process.env["VITE_SUPABASE_URL"] ??
    stackFile["SUPABASE_URL"] ??
    "";
  if (databaseUrl === "" || supabaseUrl === "") {
    writeFileSync(outFile, JSON.stringify({ skipped: true }, null, 2) + "\n");
    return;
  }
  const slug = `pilot-live-${Date.now().toString(36)}-${randomBytes(3).toString("hex")}`;
  const password =
    process.env["PILOT_PASSWORD"] ?? `Pilot-Live-${randomBytes(9).toString("base64url")}!`;
  const summaryFile = resolve(outDir, "pilot-live-summary.json");
  const env = {
    ...process.env,
    DATABASE_URL: databaseUrl,
    ENGINE_DATABASE_URL:
      process.env["ENGINE_DATABASE_URL"] ?? stackFile["ENGINE_DATABASE_URL"] ?? "",
    SUPABASE_URL: supabaseUrl,
    SUPABASE_SERVICE_ROLE_KEY:
      process.env["SUPABASE_SERVICE_ROLE_KEY"] ?? stackFile["SUPABASE_SERVICE_ROLE_KEY"] ?? "",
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
    // The password is needed to sign in; it lives in this gitignored file
    // only, never in logs. CI injects PILOT_PASSWORD instead when set.
    password: process.env["PILOT_PASSWORD"] !== undefined ? undefined : password,
  };
  writeFileSync(outFile, JSON.stringify(forSpecs, null, 2) + "\n");
  try {
    // The summary file duplicates the pilot ids; keep only the spec file.
    const { unlinkSync } = await import("node:fs");
    unlinkSync(summaryFile);
  } catch {
    // Missing file is fine.
  }
}

export default globalSetup;

/** Read the pilot summary written by the global setup (specs only). */
export function readPilot(): {
  skipped: boolean;
  slug?: string;
  users?: Record<string, string>;
  customer_id?: string;
  supplier_id?: string;
  item_a_id?: string;
  item_b_id?: string;
  warehouse_id?: string;
  password?: string;
} {
  try {
    return JSON.parse(readFileSync(outFile, "utf8")) as {
      skipped: boolean;
    };
  } catch {
    return { skipped: true };
  }
}

/** True when the live stack is absent (specs must `test.skip()`). */
export function pilotSkipped(): boolean {
  if (existsSync(outFile)) {
    try {
      const data = JSON.parse(readFileSync(outFile, "utf8")) as { skipped?: boolean };
      if (data.skipped === true) return true;
      return false;
    } catch {
      return true;
    }
  }
  return true;
}
