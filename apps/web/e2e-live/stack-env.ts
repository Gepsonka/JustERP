/**
 * Stack environment fallback for the live-stack pilot project (issue #58).
 *
 * The config, the global setup and the spec helpers all read
 * `process.env` first and then the ticket's stack files, so the
 * documented one-liner works from a clean shell. Values are never
 * printed or logged. Empty strings count as missing (an exported but
 * empty variable must not shadow the stack file).
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const thisDir = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(thisDir, "..", "..", "..");

/** Browser-side alias for a server-side variable (read either way). */
const ALIASES: Record<string, string[]> = {
  SUPABASE_URL: ["VITE_SUPABASE_URL"],
  SUPABASE_ANON_KEY: ["VITE_SUPABASE_ANON_KEY"],
};

let cache: Record<string, string> | null = null;

/**
 * Parsed stack file contents (empty when no stack file exists). Both
 * files contribute: `.stack-demo.env` first, `.stack.env` merged over
 * it (the demo file only adds demo credentials, never endpoints, and
 * the ticket's own stack file always wins for shared keys).
 */
export function loadStackFile(): Record<string, string> {
  if (cache !== null) return cache;
  const out: Record<string, string> = {};
  for (const name of [".stack-demo.env", ".stack.env"]) {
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
    } catch {
      continue;
    }
  }
  cache = out;
  return out;
}

function nonEmpty(value: string | undefined): string | null {
  return value !== undefined && value !== "" ? value : null;
}

/**
 * One stack variable: `process.env` first (plus its `VITE_...` aliases),
 * then the merged stack files (plus their aliases). Never logs the value.
 */
export function stackEnv(name: string): string {
  const direct = nonEmpty(process.env[name]);
  if (direct !== null) return direct;
  for (const alias of ALIASES[name] ?? []) {
    const aliased = nonEmpty(process.env[alias]);
    if (aliased !== null) return aliased;
  }
  const file = loadStackFile();
  const fallback = nonEmpty(file[name]);
  if (fallback !== null) return fallback;
  for (const alias of ALIASES[name] ?? []) {
    const aliased = nonEmpty(file[alias]);
    if (aliased !== null) return aliased;
  }
  return "";
}

/**
 * JWT settings for the API: explicit environment (or stack file) first,
 * otherwise derived from the Supabase URL the same way the branch-stack
 * helper and `.env.example` derive them.
 */
export function jwtEnv(supabaseUrl: string): {
  JWT_JWKS_URL: string;
  JWT_ISS: string;
  JWT_AUD: string;
} {
  const base = supabaseUrl.replace(/\/$/, "");
  return {
    JWT_JWKS_URL:
      stackEnv("JWT_JWKS_URL") !== ""
        ? stackEnv("JWT_JWKS_URL")
        : `${base}/auth/v1/.well-known/jwks.json`,
    JWT_ISS: stackEnv("JWT_ISS") !== "" ? stackEnv("JWT_ISS") : `${base}/auth/v1`,
    JWT_AUD: stackEnv("JWT_AUD") !== "" ? stackEnv("JWT_AUD") : "authenticated",
  };
}
