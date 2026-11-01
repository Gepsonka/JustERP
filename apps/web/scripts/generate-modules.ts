/**
 * Build-time frontend module discovery (ARCHITECTURE.md §17.5, Phase 1).
 *
 * Scans `modules/*\/frontend/package.json`, orders the installed frontend
 * modules by the `depends` list in each `module.yaml`, and writes
 * `apps/web/src/modules/index.ts` importing every installed frontend module.
 *
 *   pnpm --filter @justerp/web build:modules          regenerate src/modules/index.ts
 *   pnpm --filter @justerp/web build:modules --check  fail if src/modules/index.ts is stale
 *
 * (`apps/web/src/modules/index.test.ts` fails when the committed file is stale.)
 */
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const WEB_PKG = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const REPO_ROOT = resolve(WEB_PKG, "..", "..");
const INDEX_PATH = join(WEB_PKG, "src", "modules", "index.ts");

export interface DiscoveredFrontendModule {
  /** Module name from `module.yaml` (e.g. `core`). */
  moduleName: string;
  /** Module version from `module.yaml` (e.g. `0.3.0`). */
  version: string;
  /** Frontend package name from `frontend/package.json`. */
  packageName: string;
  /** Names of modules this module depends on (frontend or not). */
  depends: string[];
}

/** Module names from a `module.yaml` `depends:` list, inline (`[a, b]`) or block (`- a >=1`). */
export function parseDepends(manifest: string): string[] {
  const inline = manifest.match(/^depends:\s*\[(.*?)\]/m)?.[1];
  const block = manifest.match(/^depends:\s*\n((?:[ \t]+-.*\n?)*)/m)?.[1];
  const items =
    inline !== undefined
      ? inline.split(",").map((item) => item.trim())
      : (block ?? "").split("\n").map((line) => line.trim().replace(/^-\s*/, ""));
  return items
    .filter((item) => item.length > 0)
    .map((item) => item.split(/[\s<>=!~]/)[0] as string);
}

function parseName(manifest: string, fallback: string): string {
  const match = manifest.match(/^name:\s*(.+)$/m);
  if (!match) return fallback;
  return (match[1] as string).trim().replace(/^["']|["']$/g, "");
}

/** Module version from `module.yaml`; `""` when absent (unknown to the loader). */
function parseVersion(manifest: string): string {
  const match = manifest.match(/^version:\s*(.+)$/m);
  if (!match) return "";
  return (match[1] as string).trim().replace(/^["']|["']$/g, "");
}

/** Every directory under `modules/` that ships a frontend package. */
export function discoverFrontendModules(repoRoot: string = REPO_ROOT): DiscoveredFrontendModule[] {
  const found: DiscoveredFrontendModule[] = [];
  for (const dir of readdirSync(join(repoRoot, "modules"), { withFileTypes: true })) {
    if (!dir.isDirectory()) continue;
    let manifest: string;
    let packageJson: string;
    try {
      manifest = readFileSync(join(repoRoot, "modules", dir.name, "module.yaml"), "utf8");
      packageJson = readFileSync(
        join(repoRoot, "modules", dir.name, "frontend", "package.json"),
        "utf8",
      );
    } catch {
      continue;
    }
    let parsed: { name?: string };
    try {
      parsed = JSON.parse(packageJson) as { name?: string };
    } catch {
      throw new Error(`modules/${dir.name}/frontend/package.json is not valid JSON.`);
    }
    const packageName = parsed.name;
    if (typeof packageName !== "string" || packageName.length === 0) {
      throw new Error(`modules/${dir.name}/frontend/package.json needs a non-empty "name".`);
    }
    found.push({
      moduleName: parseName(manifest, dir.name),
      version: parseVersion(manifest),
      packageName,
      depends: parseDepends(manifest),
    });
  }
  return found.sort((a, b) => a.moduleName.localeCompare(b.moduleName));
}

/**
 * Order modules so dependencies come first (Kahn's algorithm, stable by
 * name). Dependencies without a frontend package need no ordering. Throws on
 * dependency cycles.
 */
export function sortByDependency(
  modules: readonly DiscoveredFrontendModule[],
): DiscoveredFrontendModule[] {
  const byName = new Map(modules.map((mod) => [mod.moduleName, mod]));
  const indegree = new Map<string, number>();
  const outgoing = new Map<string, string[]>();
  for (const mod of modules) {
    indegree.set(mod.moduleName, 0);
    outgoing.set(mod.moduleName, []);
  }
  for (const mod of modules) {
    for (const dep of mod.depends) {
      if (!byName.has(dep)) continue;
      indegree.set(mod.moduleName, (indegree.get(mod.moduleName) as number) + 1);
      (outgoing.get(dep) as string[]).push(mod.moduleName);
    }
  }
  const ready = [...indegree.entries()]
    .filter(([, degree]) => degree === 0)
    .map(([name]) => name)
    .sort();
  const ordered: DiscoveredFrontendModule[] = [];
  while (ready.length > 0) {
    const name = ready.shift() as string;
    ordered.push(byName.get(name) as DiscoveredFrontendModule);
    for (const next of (outgoing.get(name) as string[]).sort()) {
      const remaining = (indegree.get(next) as number) - 1;
      indegree.set(next, remaining);
      if (remaining === 0) ready.push(next);
    }
    ready.sort();
  }
  if (ordered.length !== modules.length) {
    const stuck = modules
      .map((mod) => mod.moduleName)
      .filter((name) => !ordered.some((mod) => mod.moduleName === name))
      .sort();
    throw new Error(`Circular frontend module dependencies involving: ${stuck.join(", ")}.`);
  }
  return ordered;
}

function toIdentifier(packageName: string, used: Set<string>): string {
  const short = packageName.replace(/^@[^/]*\//, "").replace(/^(module|frontend)-/, "");
  let base =
    short
      .split(/[^A-Za-z0-9]+/)
      .filter((part) => part.length > 0)
      .map((part, index) =>
        index === 0 ? part.toLowerCase() : part.slice(0, 1).toUpperCase() + part.slice(1),
      )
      .join("") + "Module";
  if (/^[0-9]/.test(base)) base = `_${base}`;
  let identifier = base;
  for (let n = 2; used.has(identifier); n += 1) identifier = `${base}${n}`;
  used.add(identifier);
  return identifier;
}

/** Render the content of `src/modules/index.ts` for the discovered modules. */
export function renderModulesIndex(modules: readonly DiscoveredFrontendModule[]): string {
  const used = new Set<string>();
  const entries = modules.map((mod) => ({
    identifier: toIdentifier(mod.packageName, used),
    packageName: mod.packageName,
  }));
  const imports = entries.map((entry) => `import ${entry.identifier} from "${entry.packageName}";`);
  const identifiers = entries.map((entry) => entry.identifier);
  const header = [
    "// GENERATED by apps/web/scripts/generate-modules.ts — do not edit.",
    "// Regenerate with `pnpm --filter @justerp/web build:modules`.",
    'import type { FrontendModule } from "@justerp/engine";',
    ...imports,
    "",
    "/** Every installed frontend module, in module dependency order. */",
    "export const frontendModules: FrontendModule[] = [",
    ...identifiers.map((id) => `  ${id},`),
    "];",
    "",
    "/** Build-time module versions by name (the runtime loader's baseline). */",
    "export const frontendModuleVersions: Record<string, string> = {",
    ...modules.map((mod) => `  ${JSON.stringify(mod.moduleName)}: ${JSON.stringify(mod.version)},`),
    "};",
    "",
  ];
  return `${header.join("\n")}\n`;
}

/** Discover, sort and render the module list for `repoRoot`. */
export function generateModulesIndex(repoRoot: string = REPO_ROOT): string {
  return renderModulesIndex(sortByDependency(discoverFrontendModules(repoRoot)));
}

function fail(message: string): never {
  console.error(message);
  process.exit(1);
}

function main(): void {
  const content = generateModulesIndex();
  if (process.argv.includes("--check")) {
    let current: string;
    try {
      current = readFileSync(INDEX_PATH, "utf8");
    } catch {
      fail(`${INDEX_PATH} is missing: run pnpm --filter @justerp/web build:modules.`);
    }
    if (current !== content) {
      fail(`${INDEX_PATH} is out of date: run pnpm --filter @justerp/web build:modules.`);
    }
    console.log("modules index is up to date");
  } else {
    mkdirSync(dirname(INDEX_PATH), { recursive: true });
    writeFileSync(INDEX_PATH, content);
    console.log(`wrote ${INDEX_PATH}`);
  }
}

main();
