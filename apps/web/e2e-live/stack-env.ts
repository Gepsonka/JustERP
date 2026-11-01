/**
 * Stack environment fallback for the live-stack pilot project (issue #58).
 *
 * Both the global setup and the spec helpers read `process.env` first
 * and then the same stack files (`.stack.env`, `.stack-demo.env`) from
 * the repository root, so the documented one-liner works from a clean
 * shell. Values are never printed or logged.
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const thisDir = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(thisDir, "..", "..", "..");

let cache: Record<string, string> | null = null;

/** Parsed stack file contents (empty when no stack file exists). */
export function loadStackFile(): Record<string, string> {
  if (cache !== null) return cache;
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
  cache = out;
  return out;
}

/**
 * One stack variable: `process.env` first, then the `VITE_...` browser
 * alias where one exists, then the stack file. Never logs the value.
 */
export function stackEnv(name: string): string {
  const direct = process.env[name];
  if (direct !== undefined && direct !== "") return direct;
  if (name === "SUPABASE_URL") {
    const vite = process.env["VITE_SUPABASE_URL"];
    if (vite !== undefined && vite !== "") return vite;
  }
  if (name === "SUPABASE_ANON_KEY") {
    const vite = process.env["VITE_SUPABASE_ANON_KEY"];
    if (vite !== undefined && vite !== "") return vite;
  }
  const fallback = loadStackFile()[name];
  if (typeof fallback === "string" && fallback !== "") return fallback;
  if (name === "SUPABASE_URL") {
    const viteFile = loadStackFile()["VITE_SUPABASE_URL"];
    if (typeof viteFile === "string" && viteFile !== "") return viteFile;
  }
  if (name === "SUPABASE_ANON_KEY") {
    const viteFile = loadStackFile()["VITE_SUPABASE_ANON_KEY"];
    if (typeof viteFile === "string" && viteFile !== "") return viteFile;
  }
  return "";
}
