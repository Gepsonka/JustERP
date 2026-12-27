/**
 * Everything a module registers has to show up somewhere (issue #490). The
 * registry refuses names it does not know; this suite checks the other half:
 * the app renders every name it does know, and what modules register for one
 * record type or field names one that exists.
 */
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { FrontendRegistry, STANDARD_SLOT_NAMES } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import { frontendModules } from "./index.js";

const here = dirname(fileURLToPath(import.meta.url));
const appSource = resolve(here, "..");
const repoRoot = resolve(here, "..", "..", "..", "..");

/** Names of the `<Slot name=…>` outlets in the app, with `{entity}` for the variable part. */
function outlets(): Set<string> {
  const names = new Set<string>();
  for (const file of readdirSync(appSource, { recursive: true, encoding: "utf8" })) {
    if (!file.endsWith(".tsx") || file.endsWith(".test.tsx")) continue;
    const source = readFileSync(join(appSource, file), "utf8");
    for (const match of source.matchAll(/<Slot\s+name=(?:"([^"]+)"|\{`([^`]+)`\})/g)) {
      names.add((match[1] ?? match[2] ?? "").replace("${entity}", "{entity}"));
    }
  }
  return names;
}

/** Fields of every record type the modules ship, by entity key. */
function shippedEntities(): Map<string, Set<string>> {
  const entities = new Map<string, Set<string>>();
  const read = (folder: string, extension: string): string[] => {
    try {
      return readdirSync(folder)
        .filter((name) => name.endsWith(extension))
        .map((name) => readFileSync(join(folder, name), "utf8"));
    } catch {
      return []; // This module has no such files.
    }
  };
  const add = (key: string, source: string, field: RegExp) => {
    entities.set(key, new Set([...source.matchAll(field)].map((match) => match[1] ?? "")));
  };
  for (const module of readdirSync(join(repoRoot, "modules"))) {
    for (const source of read(join(repoRoot, "modules", module, "metadata", "entities"), ".yaml")) {
      const entity = /^entity: (\w+)/m.exec(source)?.[1];
      add(`${module}.${entity}`, source, /^\s*- (?:\{ ?)?name: (\w+)/gm);
    }
    // Entities in Python (ADR 0015): one class for each file.
    const definitions = join(repoRoot, "modules", module, "src", `erp_${module}`, "definitions");
    for (const source of read(definitions, ".py")) {
      const entity = /^class (\w+)\(Entity\):/m.exec(source)?.[1];
      if (entity) add(`${module}.${entity}`, source, /^ {4}(\w+?)_? = [A-Z]\w*\(/gm);
    }
  }
  return entities;
}

describe("places modules add to", () => {
  it("are all rendered by the app", () => {
    const rendered = outlets();
    expect(STANDARD_SLOT_NAMES.filter((name) => !rendered.has(name))).toEqual([]);
  });

  it("are all known to the engine", () => {
    expect([...outlets()].filter((name) => !STANDARD_SLOT_NAMES.includes(name))).toEqual([]);
  });

  it.each(frontendModules.map((module) => [module.name, module] as const))(
    "exist for everything %s registers",
    (_name, module) => {
      expect(() => new FrontendRegistry().registerModule(module)).not.toThrow();

      const entities = shippedEntities();
      const places = Object.keys(module.slots ?? {})
        .filter((name) => !name.startsWith("app.") && !name.startsWith("{entity}."))
        .map((name) => name.split(".").slice(0, 2).join("."));
      expect(places.filter((entity) => !entities.has(entity))).toEqual([]);

      const fields = Object.keys(module.widgets ?? {}).filter((key) => key.includes("."));
      const missing = fields.filter((key) => {
        const [owner, entity, field = ""] = key.split(".");
        return entities.get(`${owner}.${entity}`)?.has(field) !== true;
      });
      expect(missing).toEqual([]);
    },
  );
});
